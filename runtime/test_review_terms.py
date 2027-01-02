"""Review cases, adversarial negative checks, concurrency, real MCP/HTTP wire tests,
and Playwright Chrome+WebKit UI tests for review terms (hold/release/aside), findings/late results, H7 multi-candidate
reopen guard, and standing roles. Synthetic data only, isolated disposable stores, zero external network.

Reproduction matrix (D01-D22):
  D01: past failure investigation (planned v1 findings separated from completed status/pending)
  D02: past failure investigation (legacy task via typed late=True result, preserving legacy/protected holds)
  D03: Actual current task failure (status=failed, non-empty pending) refused for report_only
  D04-D10: H4 7 non-regex user phrasings of review hold via record_review_term(hold)
  D11: Normal task default report
  D12: User hold then later explicit same-task direct user message releasing review (no extra confirmation click)
  D13: Direct user button release and 1-click revert back to hold
  D14: Same-message tie (hold + release on same source_message, both orders) -> hold wins
  D15: Chronological user source precedence (m1 hold -> m2 release -> m3 hold -> button release -> m4 hold)
  D16: Unscoped side remark (aside) prevents false-positive regex hold with alarm, never releases active hold
  D17: Reopen/resume lifecycle: cycle-1 result-scoped hold ends; task-scoped hold persists
  D18: Conclusion/scope change: result-scoped release never transfers to changed conclusion; earlier results stay in history
  D19: Expired old review card + current explicit user hold + unresolved permissions/decisions/children/new-evidence
  D20: _observation skips legitimate review-term events while protecting original evidence_event and _words_after binding
  D21: H7 multi-candidate reopen blocked without direct user task binding; direct binding opens only target
  D22: standing role separate from finite tasks; conversion only by user button or explicit exact-task instruction
"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import unittest
from test_chat import ended_as_before
from unittest.mock import patch


from chat import Chats, REVIEW_TERM
from store import Refused, Store, USER
from test_cards import CardCase
import test_contracts as ct
import test_server as ts
import test_ui


H4_SEVEN = (
    ("D04", "자료 정리해 줘. 결과 나오면 나 먼저 보고 넘어가자", "결과 나오면 나 먼저 보고 넘어가자"),
    ("D05", "자료 정리해 줘. 끝내기 전에 내 OK 받아", "끝내기 전에 내 OK 받아"),
    ("D06", "자료 정리해 줘. 내가 최종 사인해야 끝나", "내가 최종 사인해야 끝나"),
    ("D07", "자료 정리해 줘. 완료 누르기 전에 나한테 보여줘", "완료 누르기 전에 나한테 보여줘"),
    ("D08", "자료 정리해 줘. 바로 닫지 말고 나한테 올려줘", "바로 닫지 말고 나한테 올려줘"),
    ("D09", "자료 정리해 줘. 최종 확정 전 내 확인 필수", "최종 확정 전 내 확인 필수"),
    ("D10", "자료 정리해 줘. 이건 내가 보고 괜찮다 해야 끝내", "이건 내가 보고 괜찮다 해야 끝내"),
)


def span(text, quote):
    start = text.index(quote)
    return quote, start, start + len(quote)


def as_marked_before(store, prior_summary):
    """Results are kept as an earlier version wrote them when it took other words for another conclusion. The records only take additions."""
    log = store._log

    def write(db, now, actor, ref, action, turn=None, **data):
        if action == "끝냄":
            data |= {"conclusion_changed": True, "prior_summary": prior_summary}
        return log(db, now, actor, ref, action, turn, **data)
    return patch.object(store, "_log", write)


class ReviewCases(CardCase):
    """Exact reproduction of all 22 design cases (D01-D22)."""

    def typed_take(self, ask, chat=None, **plan_overrides):
        h = chat or self.c.open("elm", ask[:20])["id"]
        _, m = self.say(ask, chat=h)
        plan = ct.PLAN | plan_overrides
        t = self.c.reply("elm", h, [m], "맡겠습니다.", "taking", ask[:24], "끝", self.at(200),
                         report_only=plan["review"] == "report",
                         contract=dict(v=1, responsibility="take", plan=plan))["task"]["id"]
        if plan["review"] == "required":
            self.classify(t, "hold")  # what the user asked for, quoted: this is what holds
        self.now += 60
        return h, m, t

    def record_term(self, t, m, text, quote, term, scope="task", turn=None, me="elm", **more):
        q, s, e = span(text, quote)
        return self.c.record_review_term(me, t, turn or self.c.task(t)["turn"], term, m, q, s, e, scope=scope, **more)

    def test_d01_past_failure_investigation_planned(self):
        h, m, t = self.typed_take("어제 야간 배치 실패 원인 조회해서 보고해 줘", outside="none")
        self.classify(t)
        findings = ["어제 03:00 배치 job-42 타임아웃으로 실패함", "DB 락 경합 42초 확인"]
        out = self.c.done("elm", t, 1, "completed", "어제 배치 작업이 DB 락 경합으로 실패했습니다. 원인 조회를 마쳤습니다.",
                          ["배치 로그 sample 확인", "락 통계 조회 완료"], report_only=True,
                          contract=ct.result(m, outside="none", findings=findings))
        self.assertEqual(out["task"]["result"], "completed")
        rec = self.c.task(t)
        self.assertEqual(rec["contract"]["findings"], findings)
        self.assertEqual(rec["contract"]["status"], "completed")
        self.assertEqual(rec["contract"]["pending"], [])

    def test_d02_past_failure_investigation_typed_late_result(self):
        h = self.c.open("elm", "후행")["id"]
        _, m = self.say("어제 배치 실패 원인 조회해 줘", chat=h)
        t = self.c.reply("elm", h, [m], "조회할게요.", "taking", "배치 실패 조회", "원인 파악", self.at(200))["task"]["id"]
        self.classify(t)
        # Neither a missing contract nor a result that does not say `late` keeps a success open.
        for i, typed in enumerate((False, True)):
            _, other = self.say(f"배치 {i} 실패 원인도 조회해 줘", chat=h)
            loose = self.c.reply("elm", h, [other], "조회할게요.", "taking", f"배치 {i} 조회", "원인 파악", self.at(200))["task"]["id"]
            told = self.c.done("elm", loose, 1, "completed", "원인을 확인했습니다.", ["로그"], report_only=True,
                               contract=ct.result(other, outside="none") if typed else None)
            self.assertEqual(told["task"]["result"], "completed")
        # Typed late=True result succeeds for delivery while keeping protected checks active
        findings = ["어제 03:00 배치 타임아웃으로 실패함"]
        out = self.c.done("elm", t, 1, "completed", "어제 배치가 타임아웃으로 실패했습니다. 원인 조회 완료.",
                          ["로그 sample 확인"], report_only=True,
                          contract=ct.result(m, outside="none", findings=findings, late=True))
        self.assertEqual(out["task"]["result"], "completed")
        self.assertEqual(self.c.task(t)["contract"]["findings"], findings)

        # The typed result cannot erase pending work, permission, or a user hold.
        for kind in ("user_hold", "permission", "promise"):
            with self.subTest(kind=kind):
                h2 = self.c.open("elm", f"보호 {kind}")["id"]
                ask = "어제 배치 실패 조회해 줘. 내가 검수할게" if kind == "user_hold" else "어제 배치 실패 조회해 줘"
                _, m2 = self.say(ask, chat=h2)
                t2 = self.c.reply("elm", h2, [m2], "네.", "taking", f"조회 {kind}", "끝", self.at(200))["task"]["id"]
                self.classify(t2, "hold" if kind == "user_hold" else "no_effect")
                if kind == "permission":
                    d = self.c.propose("elm", t2, "재실행할까요?", ["예", "아니요"], "", "권한", "permission")["decision"]["id"]
                    self.now += 60
                    self.answer(self.words("잠깐", chat=h2, cards=[d])[0], chat=h2)
                summary = "내일 다시 확인하겠습니다." if kind == "promise" else "어제 배치 실패 원인 확인 완료."
                scope = "external" if kind == "external" else "delivery"
                with self.assertRaises(Refused):
                    self.c.done("elm", t2, 1, "completed", summary, ["로그 sample"], report_only=True,
                                contract=ct.result(m2, scope=scope, outside="none", findings=findings, late=True,
                                                   pending=["재확인"] if kind == "promise" else []))

        # An outside lookup taken on without a plan needs no separate record of evidence to be told, and telling it allows nothing.
        h3 = self.c.open("elm", "외부 조회")["id"]
        _, m3 = self.say("어제 배치 실패 조회해 줘", chat=h3)
        t3 = self.c.reply("elm", h3, [m3], "네.", "taking", "외부 조회", "끝", self.at(200))["task"]["id"]
        told = self.c.done("elm", t3, 1, "completed", "어제 배치 실패 원인 확인 완료.", ["로그 sample"], report_only=True,
                           contract=ct.result(m3, scope="external", outside="none", findings=findings, late=True))
        self.assertEqual(told["task"]["result"], "completed")
        self.assertNotIn("authorization", self.s.get(t3)["history"][-1])

    def test_d03_current_task_failed_goes_to_review(self):
        h, m, t = self.typed_take("어제 배치 실패 원인 조회해 줘", outside="none")
        failed = ct.result(m, outside="none", status="failed", pending=["로그 서버 접속 복구 후 재조회"], follow_up="review",
                           findings=["어제 03:00 배치 실패 기록 일부만 확인"])
        with self.assertRaises(Refused):
            self.c.done("elm", t, 1, "completed", "실패했습니다.", ["로그 오류"], report_only=True, contract=failed)
        out = self.c.done("elm", t, 1, "not_completed", "로그 서버 접속 불가로 조회를 마치지 못했습니다.", ["접속 타임아웃"], contract=failed)
        self.assertEqual((out["task"]["holder"], self.c.task(t)["view"]), (USER, "failed"))

    def test_d04_to_d10_h4_seven_other_phrasings_hold(self):
        for code, ask, quote in H4_SEVEN:
            with self.subTest(code=code, quote=quote):
                h, m, t = self.typed_take(ask, outside="none")
                rec = self.record_term(t, m, ask, quote, "hold", scope="task")
                self.assertTrue(rec["recorded"])
                self.assertEqual(rec["review_terms"]["state"], "held")
                self.assertEqual(rec["review_terms"]["origin"], "assistant_interpreted")
                self.assertEqual(rec["review_terms"]["source"]["quote"], quote)
                with self.assertRaises(Refused):
                    self.c.done("elm", t, 1, "completed", "정리 완료", ["표"], report_only=True, contract=ct.result(m, outside="none"))
                # Review submission still works normally
                self.c.done("elm", t, 1, "completed", "정리 완료", ["표"], contract=ct.result(m, outside="none"))
                self.assertEqual(self.c.task(t)["holder"], USER)

    def test_d11_normal_task_default_report(self):
        h, m, t = self.typed_take("주간 메모 정리해서 알려 줘", outside="none")
        self.assertEqual(self.c.task(t)["review_terms"]["state"], "default_report")
        self.classify(t)
        out = self.c.done("elm", t, 1, "completed", "정리했습니다.", ["메모 3건"], report_only=True, contract=ct.result(m, outside="none"))
        self.assertEqual(out["task"]["result"], "completed")

    def test_d12_direct_user_message_releases_hold_without_extra_click(self):
        h, m1, t = self.typed_take("문서 정리해 줘. 내가 검수할게", review="required", outside="none")
        with self.assertRaises(Refused):
            self.c.done("elm", t, 1, "completed", "정리 완료", ["근거"], report_only=True, contract=ct.result(m1, outside="none"))
        msg2 = "이 작업은 그냥 검수 없이 바로 보고하고 끝내 줘"
        m2, _ = self.words(msg2, chat=h, task=t)
        self.answer(m2, chat=h)
        rec = self.record_term(t, m2, msg2, "그냥 검수 없이 바로 보고하고 끝내 줘", "release", scope="task")
        self.assertEqual(rec["review_terms"]["state"], "released")
        self.assertEqual(rec["review_terms"]["origin"], "assistant_interpreted")
        # No separate consent_report button click required, and report_consent stays separate (not forged!)
        self.assertNotIn("report_consent", self.c.task(t))
        out = self.c.done("elm", t, 1, "completed", "정리 완료", ["근거"], report_only=True, contract=ct.result(m1, outside="none"))
        self.assertEqual(out["task"]["result"], "completed")

    def test_d13_direct_user_button_release_and_revert(self):
        h, m1, t = self.typed_take("문서 정리해 줘. 내가 검수할게", review="required", outside="none")
        res = self.c.act(t, 1, "review_term", term="release", scope="task", seen=self.c.task(t)["review_terms"]["seen"], basis=self.c.task(t)["review_terms"]["basis"])
        self.assertEqual((res["review_terms"]["state"], res["review_terms"]["origin"]), ("released", "user_button"))
        # User reverts back to hold with direct button
        rev = self.c.act(t, 1, "review_term", term="hold", scope="task", reverts=res["event"])
        self.assertEqual((rev["review_terms"]["state"], rev["review_terms"]["origin"]), ("held", "user_button"))
        with self.assertRaises(Refused):
            self.c.done("elm", t, 1, "completed", "정리 완료", ["근거"], report_only=True, contract=ct.result(m1, outside="none"))
        # User releases again with direct button -> succeeds
        self.c.act(t, 1, "review_term", term="release", scope="task", seen=self.c.task(t)["review_terms"]["seen"], basis=self.c.task(t)["review_terms"]["basis"])
        out = self.c.done("elm", t, 1, "completed", "정리 완료", ["근거"], report_only=True, contract=ct.result(m1, outside="none"))
        self.assertEqual(out["task"]["result"], "completed")

    def test_d14_same_message_tie_always_holds(self):
        # Order A: reversal in same message is fail-closed immediately (#1)
        h0, m0, t0 = self.typed_take("문서 정리해 줘", review="required", outside="none")
        rev_text = "그냥 보고로 끝내 줘, 아 잠깐 그래도 최종은 내가 보고 끝낼게"
        mr, _ = self.words(rev_text, chat=h0, task=t0)
        self.answer(mr, chat=h0)
        with self.assertRaises(Refused):
            self.record_term(t0, mr, rev_text, "그냥 보고로 끝내 줘", "release", scope="task")
        self.assertEqual(self.c.task(t0)["review_terms"]["state"], "held")

        # Order B: clean message where release is recorded first, then hold on same source_message -> hold wins tie
        h1, m1, t1 = self.typed_take("문서 정리해 줘", review="required", outside="none")
        text = "그냥 보고로 끝내 줘"
        m2, _ = self.words(text, chat=h1, task=t1)
        self.answer(m2, chat=h1)
        self.record_term(t1, m2, text, text, "release", scope="task")
        self.assertEqual(self.c.task(t1)["review_terms"]["state"], "released")
        self.record_term(t1, m2, text, text, "hold", scope="task")
        self.assertEqual(self.c.task(t1)["review_terms"]["state"], "held")
        with self.assertRaises(Refused):
            self.c.done("elm", t1, 1, "completed", "정리 완료", ["근거"], report_only=True, contract=ct.result(m1, outside="none"))

        # Order C: hold recorded first on m4, then release attempted on same m4 -> refused & stays held
        h2, m3, t2 = self.typed_take("문서 정리해 줘", outside="none")
        m4, _ = self.words(text, chat=h2, task=t2)
        self.answer(m4, chat=h2)
        self.record_term(t2, m4, text, text, "hold", scope="task")
        with self.assertRaises(Refused):
            self.record_term(t2, m4, text, text, "release", scope="task")
        self.assertEqual(self.c.task(t2)["review_terms"]["state"], "held")

    def test_d15_chronological_user_source_order(self):
        h, m1, t = self.typed_take("정리해 줘", outside="none")
        w2 = "결과 나오면 나 먼저 보고 넘어가자"
        m2, _ = self.words(w2, chat=h, task=t)
        self.answer(m2, chat=h)
        self.record_term(t, m2, w2, w2, "hold")
        self.assertEqual(self.c.task(t)["review_terms"]["state"], "held")
        w3 = "그냥 바로 보고해 줘"
        m3, _ = self.words(w3, chat=h, task=t)
        self.answer(m3, chat=h)
        self.record_term(t, m3, w3, w3, "release")
        self.assertEqual(self.c.task(t)["review_terms"]["state"], "released")
        # Back-recording an older hold on m2 cannot beat newer release on m3, while newer m4 hold beats m3
        w4 = "잠깐 끝내기 전에 내 OK 받아"
        m4, _ = self.words(w4, chat=h, task=t)
        self.answer(m4, chat=h)
        self.record_term(t, m4, w4, w4, "hold")
        self.assertEqual(self.c.task(t)["review_terms"]["state"], "held")
        # Direct button release beats m4
        self.c.act(t, 1, "review_term", term="release", scope="task", seen=self.c.task(t)["review_terms"]["seen"], basis=self.c.task(t)["review_terms"]["basis"])
        self.assertEqual(self.c.task(t)["review_terms"]["state"], "released")
        # Even newer user message m5 beats earlier button release
        w5 = "역시 내가 최종 사인해야 끝나"
        m5, _ = self.words(w5, chat=h, task=t)
        self.answer(m5, chat=h)
        self.record_term(t, m5, w5, w5, "hold")
        self.assertEqual(self.c.task(t)["review_terms"]["state"], "held")

    def test_d16_aside_prevents_false_regex_hold_but_never_releases_active_hold(self):
        # A side remark needs assistant processing but does not change the review state.
        h1, m1, t1 = self.typed_take("주간 요약해 줘", outside="none")
        self.classify(t1)
        aside_txt = "아 딴 얘기인데 다른 프로젝트 배포는 내일 내가 승인할게"
        m2, _ = self.words(aside_txt, chat=h1)
        self.answer(m2, chat=h1)
        self.assertTrue(self.c.task(t1)["review_terms"]["pending_inputs"])
        rec = self.record_term(t1, m2, aside_txt, aside_txt, "no_effect", reason="다른 프로젝트 배포 승인")
        self.assertNotIn("alarm", rec)
        self.assertEqual(self.c.done("elm", t1, 1, "completed", "요약 완료", ["표"], report_only=True, contract=ct.result(m1, outside="none"))["task"]["result"], "completed")

        # Case 2: active hold + aside -> hold stays active!
        h2, m3, t2 = self.typed_take("주간 요약해 줘", review="required", outside="none")
        m4, _ = self.words(aside_txt, chat=h2)
        self.answer(m4, chat=h2)
        self.record_term(t2, m4, aside_txt, aside_txt, "no_effect", reason="다른 프로젝트 배포 승인")
        self.assertEqual(self.c.task(t2)["review_terms"]["state"], "held")
        with self.assertRaises(Refused):
            self.c.done("elm", t2, 1, "completed", "요약 완료", ["표"], report_only=True, contract=ct.result(m3, outside="none"))

    def test_d17_reopen_ends_result_hold_but_keeps_task_hold(self):
        for scope, should_hold_after in (("result", False), ("task", True)):
            with self.subTest(scope=scope):
                h, m1, t = self.typed_take(f"표 정리 {scope}", outside="none")
                self.classify(t)
                w = "이번 결과만 내가 볼게" if scope == "result" else "이 작업은 계속 내가 검수할게"
                m2, _ = self.words(w, chat=h, task=t)
                self.answer(m2, chat=h)
                self.record_term(t, m2, w, w, "hold", scope=scope)
                self.assertEqual(self.c.task(t)["review_terms"]["state"], "held")
                # Finish cycle 1 via review -> accept
                self.c.done("elm", t, 1, "completed", "1차 결과", ["근거 1"], contract=ct.result(m1, outside="none"))
                self.c.act(t, 2, "accept", card=self.cards(h)["review"])
                # Reopen same task -> cycle 2
                self.c.act(t, 2, "reopen", "항목 하나 더 채워 줘")
                self.s.ack("elm", t, 3, self.at(200))
                if should_hold_after:
                    self.assertEqual(self.c.task(t)["review_terms"]["state"], "held")
                    with self.assertRaises(Refused):
                        self.c.done("elm", t, 3, "completed", "2차 결과", ["근거 2"], report_only=True, contract=ct.result(m1, outside="none"))
                else:
                    self.assertEqual(self.c.task(t)["review_terms"]["state"], "default_report")
                    self.classify(t)
                    out = self.c.done("elm", t, 3, "completed", "2차 결과", ["근거 2"], report_only=True, contract=ct.result(m1, outside="none"))
                    self.assertEqual(out["task"]["result"], "completed")
                    self.assertEqual([e["summary"] for e in self.s.get(t)["history"] if e["action"] == "끝냄" and e["actor"] == "elm"], ["1차 결과", "2차 결과"])

    def test_d18_result_release_never_transfers_to_changed_conclusion(self):
        # Held task with result-scoped release on R1: same conclusion succeeds; changed conclusion refused!
        h, m1, t = self.typed_take("분석 보고서", review="required", outside="none")
        self.c.done("elm", t, 1, "completed", "결론 A", ["근거 1"], contract=ct.result(m1, outside="none"))
        res_ev = self.s._look(lambda db, now: db.execute("SELECT MAX(id) FROM events WHERE ref=? AND action='끝냄'", (t,)).fetchone()[0])
        self.c.withdraw_request("elm", t, "확인", 2, "재확인", self.at(200))
        rel_txt = "이 결과만 그냥 보고로 끝내 줘"
        m2, _ = self.words(rel_txt, chat=h, task=t)
        self.answer(m2, chat=h)
        self.record_term(t, m2, rel_txt, rel_txt, "release", scope="result", result_event=res_ev)
        # Changed conclusion B MUST NOT inherit result-scoped release!
        with self.assertRaises(Refused):
            self.c.done("elm", t, 3, "completed", "완전히 달라진 결론 B", ["근거 1", "근거 2"], report_only=True, contract=ct.result(m1, outside="none"))
        # A result release is narrower than explicit append-only evidence consent.
        with self.assertRaises(Refused):
            self.c.done("elm", t, 3, "completed", "결론 A", ["근거 1", "근거 2"], report_only=True, contract=ct.result(m1, outside="none"))
        out = self.c.done("elm", t, 3, "completed", "결론 A", ["근거 1"], report_only=True, contract=ct.result(m1, outside="none"))
        self.assertEqual(out["task"]["result"], "completed")

        # Unheld task with changed conclusion after reopen: reportable, and both results stay in the history.
        h2, m3, t2 = self.typed_take("가격 비교", outside="none")
        self.classify(t2)
        self.c.done("elm", t2, 1, "completed", "후보 A가 최저가", ["표 1"], report_only=True, contract=ct.result(m3, outside="none"))
        self.c.act(t2, 1, "reopen", "세금 포함해서 다시 봐 줘")
        self.s.ack("elm", t2, 2, self.at(200))
        self.classify(t2)
        out2 = self.c.done("elm", t2, 2, "completed", "세금 포함 시 후보 B가 최저가", ["표 2"], report_only=True, contract=ct.result(m3, outside="none"))
        self.assertEqual(out2["task"]["result"], "completed")
        self.assertEqual([e["summary"] for e in self.s.get(t2)["history"] if e["action"] == "끝냄"], ["후보 A가 최저가", "세금 포함 시 후보 B가 최저가"])

    def test_d19_expired_card_stays_expired_while_user_hold_and_permissions_persist(self):
        h, m1, t = self.typed_take("보고서", review="required", outside="none")
        self.c.done("elm", t, 1, "completed", "결과", ["근거"], contract=ct.result(m1, outside="none"))
        d = self.c.propose("elm", t, "외부 게시할까요?", ["예", "아니요"], "", "게시 권한", "permission")["decision"]["id"]
        old_review = self.cards(h)["review"]
        self.now += 60
        m2, ended = self.words("잠깐 설명 좀", chat=h, cards=[old_review, d])
        self.assertEqual(set(ended), {d})
        ended_as_before(self.c, t, m2)
        # Old review card stays expired
        with self.assertRaises(Refused):
            self.c.act(t, 2, "accept", card=old_review)
        # Withdraw review to worker turn 3; explicit user hold + unresolved permission BOTH remain
        self.c.withdraw_request("elm", t, "정리", 2, "정리", self.at(200))
        self.answer(m2, chat=h)
        self.assertEqual(self.c.task(t)["review_terms"]["state"], "held")
        # Even if user releases review requirement, unresolved permission STILL blocks report AND does NOT grant permission!
        self.c.act(t, 3, "review_term", term="release", scope="task", seen=self.c.task(t)["review_terms"]["seen"], basis=self.c.task(t)["review_terms"]["basis"])
        with self.assertRaisesRegex(Refused, d):
            self.c.done("elm", t, 3, "completed", "결과", ["새 근거"], report_only=True, contract=ct.result(m1, outside="none"))
        self.assertIsNone(self.c.task(t)["decisions"][0]["choice"])

    def test_d20_observation_skips_review_term_while_protecting_evidence_binding(self):
        h = self.c.open("elm", "외부 측정")["id"]
        t, m = ct.ObjectiveReport.take_pilot(self, h=h, plan=ct.EXTERNAL | {"review": "required"})
        self.classify(t, "hold")
        # Before release, evidence_event is not exposed because the user's words hold it
        self.s.note("elm", t, "표본과 기준 비교", ct.METRICS, ct.FINDING)
        self.assertNotIn("evidence_event", self.c.about(t)["work_contract"])
        # User clicks direct button to release review (no new user words after note!)
        self.c.act(t, 1, "review_term", term="release", scope="task", seen=self.c.task(t)["review_terms"]["seen"], basis=self.c.task(t)["review_terms"]["basis"])
        # _observation skips legitimate 검수 조건 event and exposes the exact original add_note evidence_event!
        ev = self.c.about(t)["work_contract"]["evidence_event"]
        self.assertIsInstance(ev, int)
        # Forged/mismatched summary or evidence still refused!
        with self.assertRaises(Refused):
            self.c.done("elm", t, 1, "completed", "바꾼 요약", ct.METRICS, report_only=True, contract=ct.attested(m, ev))
        # A new user message on the work holds the report while it waits for an answer
        self.now += 1
        m2, _ = self.words("기준 15건으로 바꿔", chat=h, task=t)
        with self.assertRaises(Refused):
            self.c.done("elm", t, 1, "completed", ct.FINDING, ct.METRICS, report_only=True, contract=ct.attested(m, ev))
        self.answer(m2, chat=h)
        self.classify(t)
        # Fresh note after m2 succeeds
        ev2 = ct.ObjectiveReport.observe(self, t)
        out = self.c.done("elm", t, 1, "completed", ct.FINDING, ct.METRICS, report_only=True, contract=ct.attested(m, ev2))
        self.assertEqual(out["task"]["result"], "completed")

    def test_d21_h7_multi_candidate_reopen_requires_direct_binding(self):
        h = self.c.open("elm", "H7 다중 후보")["id"]
        a = self.work("보고서 A", h)
        self.tell(a, summary="결과 A", evidence=["근거 A"])
        b = self.work("보고서 B", h)
        self.tell(b, summary="결과 B", evidence=["근거 B"])
        report_a = next(x["id"] for x in self.c.show(h)["messages"] if x["text"] == "결과 A")
        self.now += 60
        # Unscoped message with 2 closed candidates -> NOT offered in can_go_on and REFUSED for both!
        m_unscoped, _ = self.words("표가 빠졌어 고쳐 줘", chat=h)
        self.assertNotIn("can_go_on", self.c.read(h, me="elm"))
        for target in (a, b):
            with self.assertRaises(Refused):
                self.c.reply("elm", h, [m_unscoped], "고칠게요.", "answered", task=target, review_action="revise",
                             review_turn=1, next_action="수정", next_check=self.at(200))
        self.assertEqual((self.s.get(a)["state"], self.s.get(b)["state"]), ("closed", "closed"))
        self.answer(m_unscoped, chat=h)
        # Direct reply to report A -> opens ONLY A, refuses B!
        m_bound, _ = self.words("이거 고쳐 줘", chat=h, reply_to=report_a)
        offered = [x["task"] for x in self.c.read(h, me="elm")["can_go_on"]["tasks"]]
        self.assertEqual(offered, [a])
        with self.assertRaises(Refused):
            self.c.reply("elm", h, [m_bound], "고칠게요.", "answered", task=b, review_action="revise",
                         review_turn=1, next_action="수정", next_check=self.at(200))
        out = self.c.reply("elm", h, [m_bound], "고칠게요.", "answered", task=a, review_action="revise",
                           review_turn=1, next_action="수정", next_check=self.at(200))
        self.assertTrue(out["reopened"])
        self.assertEqual((self.s.get(a)["state"], self.s.get(b)["state"]), ("open", "closed"))

        # Also: 1 closed task + 1 open task in same chat -> unscoped message cannot reopen closed B!
        m_unscoped2, _ = self.words("하나 더 고쳐 줘", chat=h)
        self.assertNotIn("can_go_on", self.c.read(h, me="elm"))
        with self.assertRaises(Refused):
            self.c.reply("elm", h, [m_unscoped2], "고칠게요.", "answered", task=b, review_action="revise",
                         review_turn=1, next_action="수정", next_check=self.at(200))

    def test_d22_standing_separate_and_strict_conversion(self):
        h = self.c.open("elm", "지속 역할")["id"]
        ask = "앞으로 이 갈래에서는 내가 글 올릴 때마다 체크리스트 관점으로 계속 봐 줘"
        m, _ = self.words(ask, chat=h)
        q, s, e = span(ask, "체크리스트 관점으로 계속 봐 줘")
        # Create standalone standing role -> NOT in tasks, no completion/review/deadline
        created = self.c.standing_create("elm", h, "체크리스트 상시 검토", "새 글이 올라올 때마다 체크리스트 기준으로 피드백", m, q, s, e)
        self.assertTrue(created["created"])
        sid = created["standing"]["id"]
        self.assertTrue(sid.startswith("S-"))
        self.assertEqual(self.c.show(h)["own"], [])
        self.assertEqual(self.c.state()["mine"], [])
        self.assertEqual(self.c.state()["stalled"], [])
        self.assertEqual([x["id"] for x in self.c.state()["standing"]], [sid])
        self.assertEqual([x["id"] for x in self.c.read(h, me="elm")["standing"]], [sid])
        self.answer(m, chat=h)

        # Converting an existing finite task: unscoped generic message REFUSED (no automatic conversion!)
        t = self.work("매일 뉴스 요약", h)
        generic = "그냥 계속 맡아 줘"
        m2, _ = self.words(generic, chat=h)
        q2, s2, e2 = span(generic, generic)
        with self.assertRaises(Refused):
            self.c.standing_convert("elm", t, 1, source_message=m2, quote=q2, quote_start=s2, quote_end=e2)
        self.answer(m2, chat=h)

        # Unresolved permission blocks BOTH assistant and user direct button conversion!
        d = self.c.propose("elm", t, "외부 전송할까요?", ["예", "아니요"], "", "권한", "permission")["decision"]["id"]
        self.now += 60
        self.answer(self.words("잠깐", chat=h, cards=[d])[0], chat=h)
        explicit = f"{t}은 끝나는 일이 아니라 지속 역할로 바꿔 줘"
        m3, _ = self.words(explicit, chat=h, task=t)
        q3, s3, e3 = span(explicit, explicit)
        with self.assertRaises(Refused):
            self.c.standing_convert("elm", t, 1, source_message=m3, quote=q3, quote_start=s3, quote_end=e3)
        with self.assertRaises(Refused):
            self.c.act(t, 1, "to_standing")
        # Settle permission -> explicit exact-task full-text conversion succeeds!
        self.c.withdraw("elm", d, "안 함", no_action=True)
        conv = self.c.standing_convert("elm", t, 1, source_message=m3, quote=q3, quote_start=s3, quote_end=e3)
        self.assertTrue(conv["converted"])
        self.assertEqual(conv["standing"]["from_task"], t)
        self.assertEqual((self.s.get(t)["state"], self.s.get(t)["result"]), ("closed", "cancelled"))
        self.assertEqual(self.c.task(t)["standing_id"], conv["standing"]["id"])
        self.answer(m3, chat=h)

        # User direct button conversion on a clean finite task also succeeds
        t2 = self.work("로그 모니터링", h)
        conv2 = self.c.act(t2, 1, "to_standing", title="로그 상시 모니터링", text="오류 패턴을 계속 관찰")
        self.assertEqual(conv2["standing"]["origin"], "user_button")
        self.assertEqual(self.c.task(t2)["standing_id"], conv2["standing"]["id"])


class AdversarialReviewTerms(CardCase):
    """Independent adversarial negative tests for actor, turn, result, scope, forgery, indirect quotes, and permissions."""

    def setup_held(self, h=None):
        h = h or self.c.open("elm", "적대 시험")["id"]
        _, m1 = self.say("자료 정리해 줘. 내가 검수할게", chat=h)
        t = self.c.reply("elm", h, [m1], "네", "taking", "자료 정리", "끝", self.at(200),
                         contract=dict(v=1, responsibility="take", plan=ct.PLAN | {"review": "required", "outside": "none"}))["task"]["id"]
        self.classify(t, "hold")  # "내가 검수할게", quoted: this is what holds
        self.now += 60
        return h, m1, t

    def test_forged_indirect_relayed_and_non_user_sources_refused(self):
        h, m1, t = self.setup_held()
        assistant_msg = self.c.show(h)["messages"][-1]["id"]
        # Assistant message as source -> refused
        with self.assertRaises(Refused):
            self.c.record_review_term("elm", t, 1, "release", assistant_msg, "네", 0, 1)
        # record_answer -> no user message, citing question message refused
        q = self.c.contact("elm", "question", "보고", "보고로 할까요?", t, asks="answer")["contact"]
        q_msg = self.c.show(h)["messages"][-1]["id"]
        self.s.record_answer("elm", q, "응 그냥 보고해 줘")
        with self.assertRaises(Refused):
            self.c.record_review_term("elm", t, 1, "release", q_msg, "보고", 0, 2)
        self.c.withdraw_request("elm", q, "정리", no_action=True)

        # Quoted / blockquote / fenced code / indirect relay -> refused
        indirect_cases = (
            ("> 그냥 보고로 끝내 줘", "그냥 보고로 끝내 줘"),
            ('비서가 "그냥 보고로 끝내 줘"라고 했어', "그냥 보고로 끝내 줘"),
            ("동료가 “그냥 보고로 끝내 줘”라고 전했어", "그냥 보고로 끝내 줘"),
            ("```\n그냥 보고로 끝내 줘\n```", "그냥 보고로 끝내 줘"),
            ("그냥 보고로 끝내도 되나?", "그냥 보고로 끝내도 되나?"),
            ("내가 검수할게", "내가 검수할게"),
            ("그냥 보고로 끝내 줘. 근데 내 승인 후에 완료로 해 줘", "그냥 보고로 끝내 줘"),
        )
        for text, quote in indirect_cases:
            with self.subTest(text=text):
                m, _ = self.words(text, chat=h, task=t)
                self.answer(m, chat=h)
                qs, s, e = span(text, quote)
                with self.assertRaises(Refused):
                    self.c.record_review_term("elm", t, 1, "release", m, qs, s, e)

        # Forged quote / wrong offsets / secret token -> refused
        good = "이 작업은 그냥 보고로 끝내 줘"
        mg, _ = self.words(good, chat=h, task=t)
        self.answer(mg, chat=h)
        for bad_q, bad_s, bad_e in (("다른 문구", 0, 5), ("이 작업은", 1, 6), ("이 작업은", 0, 999), ("   ", 4, 5)):
            with self.assertRaises(Refused):
                self.c.record_review_term("elm", t, 1, "release", mg, bad_q, bad_s, bad_e)

        # Original request message (m1) cannot be used to release review=required
        with self.assertRaises(Refused):
            self.c.record_review_term("elm", t, 1, "release", m1, "자료 정리해 줘", 0, 8)
        # aside on asked or task-targeted message -> refused
        with self.assertRaises(Refused):
            self.c.record_review_term("elm", t, 1, "aside", m1, "자료 정리해 줘", 0, 8)
        with self.assertRaises(Refused):
            self.c.record_review_term("elm", t, 1, "aside", mg, "이 작업은", 0, 5)

        # Past-speech / reversal mention in same message -> fail-closed REFUSED (#1)
        past_ref = "아까 내가 검수할게라고 했는데 그냥 바로 보고해 줘"
        mp, _ = self.words(past_ref, chat=h, task=t)
        self.answer(mp, chat=h)
        qp, sp, ep = span(past_ref, "그냥 바로 보고해 줘")
        with self.assertRaises(Refused):
            self.c.record_review_term("elm", t, 1, "release", mp, qp, sp, ep)

    def test_actor_turn_foreign_task_ambiguous_multitask_and_result_binding(self):
        h, m1, t1 = self.setup_held()
        _, m2 = self.say("둘째 일 해 줘", chat=h)
        t2 = self.c.reply("elm", h, [m2], "네", "taking", "둘째 일", "끝", self.at(200), report_only=True,
                          contract=dict(v=1, responsibility="take", plan=ct.PLAN | {"outside": "none"}))["task"]["id"]
        # Unscoped release in multi-task chat -> REFUSED (ambiguous target!)
        u_txt = "그냥 보고로 끝내 줘"
        mu, _ = self.words(u_txt, chat=h)
        self.answer(mu, chat=h)
        qu, su, eu = span(u_txt, u_txt)
        with self.assertRaises(Refused):
            self.c.record_review_term("elm", t1, 1, "release", mu, qu, su, eu)

        # Foreign task targeted message -> REFUSED
        mt2, _ = self.words(u_txt, chat=h, task=t2)
        self.answer(mt2, chat=h)
        with self.assertRaises(Refused):
            self.c.record_review_term("elm", t1, 1, "release", mt2, qu, su, eu)

        # Foreign chat -> REFUSED
        other_chat = self.c.open("elm", "딴 갈래")["id"]
        mf, _ = self.words(u_txt, chat=other_chat)
        self.answer(mf, chat=other_chat)
        with self.assertRaises(Refused):
            self.c.record_review_term("elm", t1, 1, "release", mf, qu, su, eu)

        # Wrong actor / wrong turn / wrong result_event -> REFUSED
        mt1, _ = self.words(u_txt, chat=h, task=t1)
        self.answer(mt1, chat=h)
        with self.assertRaises(Refused):
            self.c.record_review_term("lark", t1, 1, "release", mt1, qu, su, eu)
        with self.assertRaises(Refused):
            self.c.record_review_term("elm", t1, 2, "release", mt1, qu, su, eu)
        with self.assertRaises(Refused):
            self.c.record_review_term("elm", t1, 1, "release", mt1, qu, su, eu, scope="task", result_event=1)
        with self.assertRaises(Refused):
            self.c.record_review_term("elm", t1, 1, "release", mt1, qu, su, eu, scope="result", result_event=999999)

    def test_release_never_grants_external_permission_or_waives_objective(self):
        # External scope WITHOUT objective cannot report_only even after user releases review requirement!
        h = self.c.open("elm", "외부 권한")["id"]
        _, m = self.say("운영 서버 배포 준비해 줘", chat=h)
        t = self.c.reply("elm", h, [m], "네", "taking", "배포 준비", "완료", self.at(200),
                         contract=dict(v=1, responsibility="take", plan=dict(v=1, scope="external", review="required", outside="awaiting_approval")))["task"]["id"]
        self.c.act(t, 1, "review_term", term="release", scope="task", seen=self.c.task(t)["review_terms"]["seen"], basis=self.c.task(t)["review_terms"]["basis"])
        d = self.c.propose("elm", t, "운영에 배포할까요?", ["예", "아니요"], "", "배포 권한", "permission")["decision"]["id"]
        report = lambda: self.c.done("elm", t, 1, "completed", "배포 준비 완료", ["로그"], report_only=True, contract=ct.result(m, scope="external"))
        with self.assertRaises(Refused):
            report()
        self.assertIsNone(self.c.task(t)["decisions"][0]["choice"])
        self.c.withdraw("elm", d, "배포는 하지 않음", no_action=True)
        self.assertEqual(report()["task"]["result"], "completed")  # told, without a separate record of evidence
        end = self.s.get(t)["history"][-1]
        self.assertNotIn("authorization", end)  # and nothing was allowed by telling it
        self.assertIsNone(self.c.task(t)["decisions"][0]["choice"])


class ReviewTermsConcurrency(CardCase):
    def test_concurrent_idempotent_term_and_atomic_hold_vs_report(self):
        h = self.c.open("elm", "동시성")["id"]
        _, m1 = self.say("정리해 줘", chat=h)
        t = self.c.reply("elm", h, [m1], "네", "taking", "정리", "끝", self.at(200), report_only=True,
                         contract=dict(v=1, responsibility="take", plan=ct.PLAN | {"outside": "none"}))["task"]["id"]
        msg = "이건 내가 보고 끝낼게"
        m2, _ = self.words(msg, chat=h, task=t)
        self.answer(m2, chat=h)
        q, s, e = span(msg, msg)
        with ThreadPoolExecutor(2) as pool:
            a, b = pool.map(lambda _: self.c.record_review_term("elm", t, 1, "hold", m2, q, s, e), range(2))
        self.assertEqual(sum(bool(x.get("already_recorded")) for x in (a, b)), 1)
        self.assertEqual(len(self.events(t, REVIEW_TERM)), 1)

        # Race: user clicks direct hold vs assistant tries done(report_only=True) on unheld task
        h2 = self.c.open("elm", "경합")["id"]
        _, m3 = self.say("요약해 줘", chat=h2)
        t2 = self.c.reply("elm", h2, [m3], "네", "taking", "요약", "끝", self.at(200), report_only=True,
                          contract=dict(v=1, responsibility="take", plan=ct.PLAN | {"outside": "none"}))["task"]["id"]
        self.classify(t2)
        def run(fn):
            try:
                return ("ok", fn())
            except Refused as err:
                return ("refused", str(err))
        with ThreadPoolExecutor(2) as pool:
            res = list(pool.map(run, [
                lambda: self.c.act(t2, 1, "review_term", term="hold", scope="task"),
                lambda: self.c.done("elm", t2, 1, "completed", "요약", ["근거"], report_only=True, contract=ct.result(m3, outside="none")),
            ]))
        # Either hold won (task stays open & held) or report won (task closed & hold refused); never inconsistent!
        state = self.s.get(t2)["state"]
        if state == "closed":
            self.assertEqual((res[0][0], res[1][0]), ("refused", "ok"))
        else:
            self.assertEqual((res[0][0], res[1][0]), ("ok", "refused"))
            self.assertEqual(self.c.task(t2)["review_terms"]["state"], "held")


class ReviewTermsWire(unittest.TestCase):
    """Real Starlette + FastMCP HTTP/MCP round-trip verification."""

    setUpClass = classmethod(ts.Live.setUpClass.__func__)
    call = ts.Live.call
    ok = ts.Live.ok
    browser = ts.Live.browser

    def test_pending_routing_after_reply_on_wire(self):
        client = self.browser()
        h = self.ok("elm", "open_chat", title="대상 확인")["id"]

        def say(text):
            response = client.post("/api/say/" + h, headers={"Origin": self.url}, json={"text": text, "naming": 1})
            self.assertEqual(response.status_code, 200)
            return self.ok("elm", "read_chat", chat=h)["waiting"][-1]["id"]

        tasks = []
        for word in ("가", "나"):
            mid = say(word)
            t = self.ok("elm", "reply", chat=h, messages=[mid], result="taking", text="네", title=word,
                        done_when="표", next_check="2099-01-01T09:00:00Z", report_only=True,
                        contract=dict(v=1, responsibility="take", plan=ct.PLAN))["task"]["id"]
            tasks.append((t, mid))
        for t, mid in tasks:
            ts.classify(self, t)
        a, b = [t for t, mid in tasks]
        text = "다른 작업 보고서 > 검수 필요"
        m = say(text)
        self.ok("elm", "reply", chat=h, messages=[m], result="answered", task=a, text="네")
        term = dict(task=a, turn=1, term="no_effect", source_message=m, quote=text, quote_start=0,
                    quote_end=len(text), reason="타 작업 인용문", also_unrelated={b: 1})
        self.assertTrue(self.call("lark", ("record_review_term", term))[0].isError)
        for t, mid in tasks:
            r = self.ok("elm", "get_record", ref=t)["review_terms"]
            self.assertEqual((r["state"], r["pending_inputs"][0]["source_message"]), ("default_report", m))
        self.ok("elm", "record_review_term", **term)
        for t, mid in tasks:
            r = self.ok("elm", "get_record", ref=t)["review_terms"]
            self.assertFalse(r["pending_inputs"])
            self.assertEqual(r["entries"][-1]["source"]["full_text"], text)
            self.ok("elm", "done", task=t, turn=1, outcome="completed", summary="요약", evidence=["표"],
                    report_only=True, contract=ct.result(mid))

    def test_mcp_and_web_api_roundtrip(self):
        client = self.browser()
        h = self.ok("elm", "open_chat", title="검수 조건 시험")["id"]
        self.assertEqual(client.post("/api/say/" + h, headers={"Origin": self.url},
                                     json={"text": "정리해 줘. 결과 나오면 나 먼저 보고 넘어가자", "naming": 1}).status_code, 200)
        m1 = self.ok("elm", "read_chat", chat=h)["waiting"][-1]["id"]
        t = self.ok("elm", "reply", chat=h, messages=[m1], result="taking", text="맡겠습니다.", title="정리", done_when="완료",
                    next_check="2099-01-01T09:00:00Z", report_only=True,
                    contract=dict(v=1, responsibility="take", plan=ct.PLAN | {"outside": "none"}))["task"]["id"]
        # Assistant records hold via MCP record_review_term
        q, s, e = span("정리해 줘. 결과 나오면 나 먼저 보고 넘어가자", "결과 나오면 나 먼저 보고 넘어가자")
        rec = self.ok("elm", "record_review_term", task=t, turn=1, term="hold", source_message=m1, quote=q, quote_start=s, quote_end=e)
        self.assertEqual(rec["review_terms"]["state"], "held")
        # Report refused over MCP while held
        self.assertTrue(self.call("elm", ("done", dict(task=t, turn=1, outcome="completed", summary="완료", evidence=["표"],
                                                       report_only=True, contract=ct.result(m1, outside="none"))))[0].isError)
        # CSRF / origin guard on user direct review_term button
        self.assertEqual(client.post("/api/tasks/" + t, headers={"Origin": "https://evil.example"},
                                     json={"turn": 1, "action": "review_term", "term": "release", "scope": "task", "seen": rec["review_terms"]["seen"], "basis": rec["review_terms"]["basis"]}).status_code, 403)
        # User direct button releases over HTTP API
        r = client.post("/api/tasks/" + t, headers={"Origin": self.url},
                        json={"turn": 1, "action": "review_term", "term": "release", "scope": "task", "seen": rec["review_terms"]["seen"], "basis": rec["review_terms"]["basis"]})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["review_terms"]["origin"], "user_button")
        # Now done(report_only=True) with findings succeeds over MCP
        done = self.ok("elm", "done", task=t, turn=1, outcome="completed", summary="어제 실패 원인 정리 완료", evidence=["로그 #1"],
                       report_only=True, contract=ct.result(m1, outside="none", findings=["어제 실패 1건"]))
        self.assertEqual(done["task"]["result"], "completed")

        # Standing role create & end via MCP and HTTP API
        self.assertEqual(client.post("/api/say/" + h, headers={"Origin": self.url},
                                     json={"text": "앞으로 이 갈래는 체크리스트 상시 검토 맡아 줘", "naming": 1}).status_code, 200)
        m2 = self.ok("elm", "read_chat", chat=h)["waiting"][-1]["id"]
        q2, s2, e2 = span("앞으로 이 갈래는 체크리스트 상시 검토 맡아 줘", "체크리스트 상시 검토 맡아 줘")
        st = self.ok("elm", "record_standing", action="create", chat=h, title="체크리스트 상시 검토",
                     role="새 메시지가 오면 체크리스트로 검토", source_message=m2, quote=q2, quote_start=s2, quote_end=e2)
        self.assertTrue(st["created"])
        sid = st["standing"]["id"]
        # User ends standing role over HTTP API
        r_end = client.post("/api/standing/" + sid, headers={"Origin": self.url}, json={"reason": "충분함"})
        self.assertEqual(r_end.status_code, 200)
        self.assertFalse(r_end.json()["standing"]["active"])


class CurrentAuthority(CardCase):
    """Direct commands are about a selected task or submission, not merely its conversation."""

    def command(self, t, turn, mid, text, standing=False, **more):
        if standing:
            return self.c.standing_convert("elm", t, turn, source_message=mid, quote=text,
                                           quote_start=0, quote_end=len(text))
        return self.c.record_review_term("elm", t, turn, "release", mid, text, 0, len(text), **more)

    def test_old_report_reply_does_not_select_reopened_submission(self):
        cmd = "이 결과만 검수 없이 보고해 줘"
        for target in ("none", "A", "A-with-task", "B"):
            with self.subTest(target=target):
                h = self.c.open("elm", target)["id"]
                t = self.work("비교", h)
                a = self.tell(t, summary="결론 A", evidence=["표 A"])["message"]
                self.c.act(t, 1, "reopen", "표 다시 확인")
                self.s.ack("elm", t, 2, self.at(200))
                self.c.act(t, 2, "review_term", term="hold")
                self.c.done("elm", t, 2, "completed", "결론 B", ["표 B"], contract=self.late(t))
                b = int(self.cards(h)["review"].split(".")[1])
                self.c.withdraw_request("elm", t, "확인", 3, "확인", self.at(200))
                mid, _ = self.words(cmd, chat=h, task=t if target in ("B", "A-with-task") else "",
                                    reply_to=a if target.startswith("A") else None, cards=[])
                self.answer(mid, chat=h)
                if target != "B":
                    with self.assertRaises(Refused):
                        self.command(t, 4, mid, cmd, scope="result", result_event=b)
                    with self.assertRaises(Refused):
                        self.tell(t, 4, ["표 B"], "결론 B")
                    self.assertEqual(self.facts(t)["state"], "open")
                else:
                    self.command(t, 4, mid, cmd, scope="result", result_event=b)
                    with self.assertRaises(Refused):
                        self.tell(t, 4, ["표 A"], "결론 B")
                    self.assertEqual(self.c.done("elm", t, 4, "completed", "결론 B", ["표 B"], report_only=True,
                                                 contract=self.late(t))["task"]["result"], "completed")

    def test_reply_to_review_request_must_match_this_submission_even_in_same_cycle(self):
        t = self.work("비교")
        self.c.act(t, 1, "review_term", term="hold")
        prompts = []
        for turn, label in [(1, "A"), (3, "B")]:
            self.c.done("elm", t, turn, "completed", label, ["근거 " + label])
            self.now += 60
            q, _ = self.words("다시 보여 줘", task=t)
            ended_as_before(self.c, t, q)
            self.c.read(self.h, me="elm")
            prompts.append(self.c.reply("elm", self.h, [q], "확인해 주세요", "answered", task=t,
                                        review_action="request", review_turn=turn + 1)["message"])
            self.c.withdraw_request("elm", t, "재확인", turn + 1, "확인", self.at(200))
        cmd = "이 결과만 검수 없이 보고해 줘"
        for idx, pid in enumerate(prompts):
            mid, _ = self.words(cmd, reply_to=pid, cards=[])
            self.answer(mid)
            if idx == 0:
                with self.assertRaises(Refused):
                    self.command(t, 5, mid, cmd, scope="result")
                self.assertEqual(self.c.task(t)["review_terms"]["state"], "held")
            else:
                self.command(t, 5, mid, cmd, scope="result")
                self.assertEqual(self.tell(t, 5, ["근거 B"], "B")["task"]["result"], "completed")

    def test_resume_boundary_is_actual_reopen_not_correction_id(self):
        for standing in (False, True):
            for timing in ("before", "same-second-before", "same-second-after"):
                with self.subTest(standing=standing, timing=timing):
                    h = self.c.open("elm", timing)["id"]
                    t = self.work("비교", h)
                    self.c.act(t, 1, "review_term", term="hold")
                    self.c.done("elm", t, 1, "completed", "A", ["표 A"])
                    self.c.act(t, 2, "accept", card=self.cards(h)["review"])
                    self.now += 60
                    change, _ = self.words("수정해 줘", chat=h, task=t)
                    cmd = "이 작업은 지속 역할로 바꿔 줘" if standing else "검수 없이 보고해 줘"
                    def send():
                        self.c.say(h, cmd, task=t, cards=[])
                        return self.c.read(h, me="elm")["waiting"][-1]["id"]
                    if timing != "same-second-after":
                        mid = send()
                        if timing == "before":
                            self.now += 60
                    self.c.read(h, me="elm")
                    out = self.c.reply("elm", h, [change], "수정합니다.", "answered", task=t,
                                       review_action="revise", review_turn=2, next_action="수정", next_check=self.at(200))
                    self.assertTrue(out["reopened"])
                    self.assertEqual(self.c.task(t)["review_terms"]["state"], "held")
                    if timing == "same-second-after":
                        mid = send()
                        self.command(t, 3, mid, cmd, standing)
                        self.assertEqual(self.facts(t)["result"], "cancelled" if standing else None)
                    else:
                        with self.assertRaises(Refused):
                            self.command(t, 3, mid, cmd, standing)
                        self.assertEqual(self.c.task(t)["review_terms"]["state"], "held")
                        self.assertEqual(self.facts(t)["state"], "open")
                        self.assertFalse(self.c.read(h, me="elm").get("standing"))

    def test_legacy_resume_without_boundary_rejects_ambiguous_same_second(self):
        t = self.work("합계")
        self.tell(t)
        change, _ = self.words("표 다시 확인", task=t)
        self.c.read(self.h, me="elm")
        # Older resume receipts contained only the IDs of the correction.
        with patch("store.message_boundary", return_value=None):
            self.c.reply("elm", self.h, [change], "네", "answered", task=t, review_action="revise",
                         review_turn=1, next_action="확인", next_check=self.at(200))
        cmd = "검수 없이 보고해 줘"
        ambiguous, _ = self.words(cmd, task=t)
        with self.assertRaises(Refused):
            self.command(t, 2, ambiguous, cmd)
        latest, _ = self.words(cmd, task=t)
        self.assertEqual(self.command(t, 2, latest, cmd)["review_terms"]["state"], "released")

    def test_only_the_selected_parent_can_bind_a_task_command(self):
        t = self.work("집계")
        parent = self.c.show(self.h)["messages"][-1]["id"]
        follow, _ = self.words("알았어", reply_to=parent, cards=[])
        self.answer(follow)
        cmd = "검수 없이 보고해 줘"
        indirect, _ = self.words(cmd, reply_to=follow, cards=[])
        self.answer(indirect)
        with self.assertRaises(Refused):
            self.command(t, 1, indirect, cmd)
        direct, _ = self.words(cmd, reply_to=parent, cards=[])
        self.assertEqual(self.command(t, 1, direct, cmd)["review_terms"]["state"], "released")

    def test_auto_expiry_is_never_selection(self):
        for standing in (False, True):
            for target in ("automatic", "empty", "screen-list", "selected"):
                with self.subTest(standing=standing, target=target):
                    h = self.c.open("elm", target)["id"]
                    other = self.work("다른 작업", h)
                    t = self.work("보고서", h)
                    self.c.act(t, 1, "review_term", term="hold")
                    self.c.done("elm", t, 1, "completed", "결론", ["근거"])
                    self.now += 60
                    card = self.cards(h)["review"]
                    cmd = "지속 역할로 바꿔 줘" if standing else "검수 없이 보고해 줘"
                    cards = {"empty": [], "screen-list": [card]}.get(target)
                    mid, ended = self.words(cmd, chat=h, task=t if target == "selected" else "", cards=cards)
                    self.assertEqual(ended, [])  # words end no result's card
                    self.c.withdraw_request("elm", t, "확인", 2, "확인", self.at(200))
                    self.answer(mid, chat=h)
                    if target == "selected":
                        self.command(t, 3, mid, cmd, standing)
                        if standing:
                            self.assertEqual(self.facts(t)["result"], "cancelled")
                        else:
                            self.assertEqual(self.c.task(t)["review_terms"]["state"], "released")
                    else:
                        with self.assertRaises(Refused):
                            self.command(t, 3, mid, cmd, standing)
                        self.assertEqual(self.facts(t)["state"], "open")
                        self.assertEqual(self.c.task(t)["review_terms"]["state"], "held")
                        self.assertFalse(self.c.read(h, me="elm").get("standing"))
                    self.assertEqual(self.facts(other)["state"], "open")

    def test_report_is_receipt_of_result_release_not_a_revision_or_future_grant(self):
        for button in (False, True):
            with self.subTest(button=button):
                h = self.c.open("elm", "보고 이력")["id"]
                t = self.work("보고서", h)
                self.c.act(t, 1, "review_term", term="hold")
                self.c.done("elm", t, 1, "completed", "A", ["표 A"])
                self.c.withdraw_request("elm", t, "확인", 2, "확인", self.at(200))
                if button:
                    grant = self.c.act(t, 3, "review_term", term="release", scope="result",
                                       seen=self.c.task(t)["review_terms"]["seen"], basis=self.c.task(t)["review_terms"]["basis"])
                else:
                    cmd = "이 결과만 검수 없이 보고해 줘"
                    mid, _ = self.words(cmd, chat=h, task=t)
                    self.answer(mid, chat=h)
                    grant = self.command(t, 3, mid, cmd, scope="result")
                self.tell(t, 3, ["표 A"], "A")
                for view in (self.c.task(t), self.c.about(t)):
                    rt = view["review_terms"]
                    self.assertEqual((rt["state"], rt["event"]), ("reported", grant["event"]))
                    self.assertFalse(rt["entries"][-1]["active"])
                    self.assertNotIn("lapsed_why", rt["entries"][-1])
                    self.assertNotIn("seen", rt)
                self.c.act(t, 3, "reopen", "다시 확인")
                self.s.ack("elm", t, 4, self.at(200))
                self.assertEqual(self.c.task(t)["review_terms"]["state"], "held")
                with self.assertRaises(Refused):
                    self.tell(t, 4, ["표 B"], "B")


class ReviewTermsScreen(test_ui.Page):
    """Playwright Chrome & WebKit UI verification (390px mobile + 1200px desktop)."""

    def test_review_terms_findings_history_and_standing_in_chrome_and_webkit(self):
        errors = []
        engines = list(test_ui.AskedAgain.engines(self))
        self.assertEqual([name for name, _ in engines], ["chrome", "webkit"])
        due = datetime.now(timezone.utc) + timedelta(hours=2)
        for name, engine in engines:
            for width in (390, 1200):
                with self.subTest(engine=name, width=width):
                    h = self.c.open("elm", f"UI {name} {width}")["id"]
                    ask = "문서 정리해 줘. 내가 검수할게"
                    self.c.say(h, ask, cards=[])
                    m1 = self.c.read(h)["waiting"][-1]["id"]
                    t = self.c.reply("elm", h, [m1], "맡겠습니다.", "taking", f"문서 {name} {width}", "끝", due,
                                     contract=dict(v=1, responsibility="take", plan=ct.PLAN | {"review": "required", "outside": "none"}))["task"]["id"]
                    rel = "이 작업은 그냥 검수 없이 보고해 줘"
                    self.c.say(h, rel, task=t, cards=[])
                    m2 = self.c.read(h)["waiting"][-1]["id"]
                    self.c.reply("elm", h, [m2], "알겠습니다.", "answered", contract=ct.NONE)
                    q, s, e = span(rel, "그냥 검수 없이 보고해 줘")
                    self.c.record_review_term("elm", t, 1, "release", m2, q, s, e)

                    page = test_ui.AskedAgain.at(self, engine, width, f"#task/{t}", errors)
                    press = lambda el: el.tap() if width == 390 else el.click()
                    # UI shows review terms separately, with assistant_interpreted badge, full source <mark>, server limitation, and revert button
                    rt_box = page.locator(".review-terms")
                    rt_box.wait_for()
                    self.assertIn("비서 해석", rt_box.inner_text())
                    def check_state(label, buttons):
                        rt_box.locator(".rt-head h3", has_text=label).wait_for()
                        self.assertEqual(rt_box.locator(".rt-head h3").all_inner_texts(), [label])
                        self.assertEqual(rt_box.locator(".rt-summary:visible").count(), 1)
                        self.assertEqual(rt_box.locator("button:visible").all_inner_texts(), buttons)
                        test_ui.AskedAgain.fits(self, page)
                    check_state("검수 없이 보고 가능", ["되돌리기 (검수 유지)"])
                    press(rt_box.locator("summary"))
                    self.assertIn("말뜻은 판정하지 않아요", rt_box.inner_text())
                    self.assertIn("자연어 오해 위험", rt_box.inner_text())
                    self.assertIn(rel, rt_box.locator(".rt-source blockquote").first.inner_text())
                    self.assertEqual(rt_box.locator(".rt-source mark").first.inner_text(), "그냥 검수 없이 보고해 줘")
                    self.assertIn("report consent", rt_box.inner_text())
                    test_ui.AskedAgain.fits(self, page)

                    # 1-click user revert back to hold -> badge switches to 사용자 직접 설정!
                    press(rt_box.get_by_role("button", name="되돌리기 (검수 유지)"))
                    rt_box.locator(".origin-badge", has_text="사용자 직접 설정").wait_for()
                    self.assertEqual(self.c.task(t)["review_terms"]["state"], "held")

                    check_state("검수 필요", ["검수 없이 보고 허용"])
                    # sample: When waiting review on a held task, NO redundant hold/release toggle buttons appear
                    self.c.done("elm", t, 1, "completed", "중간 결과", ["근거 0"], contract=ct.result(m1, outside="none"))
                    page.reload()
                    page.get_by_role("button", name="수락하고 끝내기").wait_for()
                    check_state("검수 필요", [])
                    test_ui.AskedAgain.fits(self, page)
                    self.c.withdraw_request("elm", t, "다시 확인", 2, "확인", due)
                    page.reload()

                    # Direct user release button -> switches to released without extra dialog!
                    press(rt_box.get_by_role("button", name="검수 없이 보고 허용"))
                    rt_box.get_by_text("검수 없이 보고 가능").wait_for()
                    self.assertEqual(self.c.task(t)["review_terms"]["state"], "released")

                    check_state("검수 없이 보고 가능", ["검수 필요로 잠그기"])
                    # Findings and earlier result display after reopen
                    self.c.done("elm", t, 3, "completed", "1차 결론", ["근거 1"], report_only=True,
                                contract=ct.result(m1, outside="none", findings=["과거 실패 1건"]))
                    self.c.act(t, 3, "reopen", "다시 확인해 줘")
                    self.s.ack("elm", t, 4, due)
                    self.classify(t)
                    with as_marked_before(self.s, "1차 결론"):  # such a record is shown like any other
                        self.c.done("elm", t, 4, "completed", "2차 새 결론", ["근거 2"], report_only=True,
                                    contract=ct.result(m1, outside="none", findings=["과거 실패 1건 재확인"]))
                    unwarned = lambda: [self.assertNotIn(words, page.locator("body").text_content()) for words in ("결론이 달라졌어요", "이전 결론", "비교 보기")]
                    page.goto(self.url + f"#chat/{h}")
                    page.reload()
                    page.get_by_text("2차 새 결론").first.wait_for()
                    page.get_by_text("1차 결론").first.wait_for()
                    unwarned()
                    page.goto(self.url + f"#task/{t}")
                    page.reload()
                    page.locator(".findings").get_by_text("과거 실패 1건 재확인").first.wait_for()
                    unwarned()
                    steps = "".join(page.locator("ol.history").all_text_contents())
                    for said in ("1차 결론", "2차 새 결론"):
                        self.assertIn(said, steps)
                    test_ui.AskedAgain.fits(self, page)

                    # Two archived side remarks must never render two more hold buttons.
                    self.c.say(h, "보고서 정리", cards=[])
                    request = self.c.read(h)["waiting"][-1]["id"]
                    side = self.c.reply("elm", h, [request], "네", "taking", "보고서", "완료", due, report_only=True,
                                        contract=dict(v=1, responsibility="take", plan=ct.PLAN | {"outside": "none"}))["task"]["id"]
                    self.classify(side)
                    for action in ("배포", "공개"):
                        words = f"다른 프로젝트 {action}는 내일 내가 승인할게"
                        self.c.say(h, words, cards=[])
                        mid = self.c.read(h)["waiting"][-1]["id"]
                        self.c.reply("elm", h, [mid], "네", "answered", contract=ct.NONE)
                        self.c.record_review_term("elm", side, 1, "aside", mid, *span(words, words), aside_action=action)
                    page.goto(self.url + f"#task/{side}")
                    check_state("일반 작업", ["검수 필요로 잠그기"])
                    press(rt_box.get_by_role("button", name="검수 필요로 잠그기"))
                    check_state("검수 필요", ["검수 없이 보고 허용"])
                    self.assertEqual(len(self.c.task(side)["review_terms"]["entries"]), 4)

                    # sample: Default open user task keeps hold/standing controls inside collapsed fold (clean page buttons + accessible!)
                    self.c.say(h, "상시 감시", cards=[])
                    m3 = self.c.read(h)["waiting"][-1]["id"]
                    t2 = self.c.reply("elm", h, [m3], "네", "taking", f"감시 {name} {width}", "계속 확인", due)["task"]["id"]
                    self.assertEqual(self.c.task(t2)["review_terms"]["state"], "default_report")
                    page.goto(self.url + f"#task/{t2}")
                    page.locator("details.fold summary", has_text="검수 조건 · 지속 역할").wait_for()
                    self.assertEqual(page.locator(".page .btn:visible").all_inner_texts(), [])
                    press(page.locator("details.fold summary", has_text="검수 조건 · 지속 역할"))
                    check_state("비서 확인 중", ["검수 필요로 잠그기"])
                    self.classify(t2)
                    self.s.note("elm", t2, "상태 조회", ["합성 기록"], "조회 완료")
                    page.reload()
                    check_state("보고 조건", ["검수 없이 보고 허용", "검수 필요로 잠그기"])
                    press(rt_box.get_by_role("button", name="검수 없이 보고 허용"))
                    check_state("검수 없이 보고 가능", ["검수 필요로 잠그기"])
                    if not page.get_by_role("button", name="지속 역할로 바꾸기").is_visible():
                        press(page.locator("details.fold summary", has_text="지속 역할").first)
                    press(page.get_by_role("button", name="지속 역할로 바꾸기"))
                    press(page.locator("dialog [type=submit]", has_text="지속 역할로 바꾸기"))
                    page.get_by_text("지속 역할로 전환됨").wait_for()
                    page.goto(self.url + f"#chat/{h}")
                    page.locator("#standing").get_by_text("완료/검수/기한 없음").wait_for()
                    test_ui.AskedAgain.fits(self, page)
                    self.assertEqual(errors, [])
                    page.context.close()

    def test_reported_result_release_after_reload_and_reopen(self):
        errors = []
        due = datetime.now(timezone.utc) + timedelta(hours=2)
        engines = list(test_ui.AskedAgain.engines(self))
        self.assertEqual([name for name, _ in engines], ["chrome", "webkit"])
        for name, engine in engines:
            for width in (375, 1280):
                with self.subTest(engine=name, width=width):
                    h = self.c.open("elm", f"보고 {name} {width}")["id"]
                    self.c.say(h, "비교해 줘", cards=[])
                    m = self.c.read(h)["waiting"][-1]["id"]
                    t = self.c.reply("elm", h, [m], "네", "taking", "비교", "완료", due)["task"]["id"]
                    self.c.act(t, 1, "review_term", term="hold")
                    self.c.done("elm", t, 1, "completed", "결론 A", ["표 A"])
                    self.c.withdraw_request("elm", t, "확인", 2, "확인", due)
                    cmd = "이 결과만 검수 없이 보고해 줘"
                    self.c.say(h, cmd, task=t, cards=[])
                    mid = self.c.read(h)["waiting"][-1]["id"]
                    self.c.reply("elm", h, [mid], "네", "answered")
                    self.c.record_review_term("elm", t, 3, "release", mid, cmd, 0, len(cmd), scope="result")
                    self.c.done("elm", t, 3, "completed", "결론 A", ["표 A"], report_only=True)
                    page = test_ui.AskedAgain.at(self, engine, width, f"#task/{t}", errors)
                    try:
                        box = page.locator(".review-terms")
                        page.reload()
                        box.wait_for()
                        self.assertEqual(box.locator("h3").all_inner_texts(), ["검수 없이 보고 완료"])
                        self.assertEqual(box.locator(".rt-summary").all_inner_texts(), ["이 결과에 한해 검수 없이 보고했어요."])
                        self.assertEqual(box.locator("button:visible").count(), 0)
                        box.locator("summary").click()
                        self.assertNotIn("결과가 변경", box.inner_text())
                        test_ui.AskedAgain.fits(self, page)
                        self.c.act(t, 3, "reopen", "다시 확인")
                        self.s.ack("elm", t, 4, due)
                        page.reload()
                        box.wait_for()
                        self.assertEqual(box.locator("h3").all_inner_texts(), ["검수 필요"])
                        self.assertEqual(box.locator("button:visible").all_inner_texts(), ["검수 없이 보고 허용"])
                        test_ui.AskedAgain.fits(self, page)
                        self.assertEqual(errors, [])
                    finally:
                        page.context.close()


class ResultLifetime(CardCase):
    """A new result is told apart by the result it is, never by reading its words: what was asked or agreed about an earlier one stays with
    that one, what the user said of the whole task stays, and no result is said to conclude otherwise than the one before."""

    typed_take, record_term = ReviewCases.typed_take, ReviewCases.record_term

    def submit(self, t, turn, summary="항목은 둘입니다.", evidence=("표",), **more):
        return self.c.done("elm", t, turn, "completed", summary, list(evidence), **more)

    def take_back(self, t, turn):
        self.c.withdraw_request("elm", t, "한 번 더 확인", turn, "확인", self.at(200))

    def held(self):
        """A result under a hold on the task, taken back: what may be asked about."""
        t = self.work("표 정리", hold=True)
        self.submit(t, 1)
        self.take_back(t, 2)
        return t

    def offer(self, t):
        return self.c.task(t).get("report_consent")

    def agree(self, t, turn, offer, **more):
        return self.c.act(t, turn, "consent_report", scope="same", basis=offer["basis"], seen=offer["seen"], **more)

    def summaries(self, t):
        return [e["summary"] for e in self.s.get(t)["history"] if e["action"] == "끝냄"]

    def unwarned(self, *views):
        for view in views:
            text = json.dumps({k: v for k, v in view.items() if k != "history"}, ensure_ascii=False)  # the history keeps what was written
            self.assertNotIn("conclusion_changed", text)
            self.assertNotIn("prior_summary", text)

    def test_a_request_about_an_earlier_result_and_its_card_end_with_that_result(self):
        t = self.held()
        self.c.ask_report("elm", t, 3, "이 결과를 검수 없이 알려도 될까요?")
        old, card = self.offer(t), self.cards()["consent"]
        self.submit(t, 3, "다시 세니 셋입니다.", ("다시 센 표",))
        self.assertIsNone(self.offer(t))
        self.assertEqual(set(self.cards()), {"review"})
        before = self.rows()
        for turn in (3, 4):
            self.refused("바뀌어", self.agree, t, turn, old, card=card)
            self.refused("바뀌어", self.c.act, t, turn, "decline_report", basis=old["basis"], card=card)
        self.assertEqual(before, self.rows())

        first = self.cards()["review"]
        self.take_back(t, 4)
        new = self.offer(t)
        self.assertEqual((new["asked"], new["granted"], new["lapsed"]), (None, None, None))  # nothing is asked for the user by itself
        self.assertNotEqual(new["basis"], old["basis"])
        self.assertNotIn("consent", self.cards())
        self.refused("바뀌어", self.agree, t, 5, old, card=card)
        self.assertTrue(self.c.ask_report("elm", t, 5, "새 결과는 검수 없이 알려도 될까요?")["requested"])
        self.assertNotEqual(self.cards()["consent"], card)
        self.refused("끝났습니다", self.agree, t, 5, self.offer(t), card=card)  # the old card on the new result
        self.submit(t, 5, "다시 세니 셋입니다.", ("다시 센 표",))  # the same words again are still another result
        self.assertNotEqual(self.cards()["review"], first)
        self.refused(".", self.c.act, t, 6, "accept", card=first)
        self.assertEqual(self.s.get(t)["state"], "open")

    def test_what_was_agreed_about_an_earlier_result_does_not_tell_a_new_one(self):
        t = self.held()
        self.agree(t, 3, self.offer(t))
        self.answer(*[m["id"] for m in self.c.read(self.h, me="elm")["waiting"]])
        self.handed_in("elm", t, 3, "completed", "항목은 둘입니다.", ["표"])  # handed in for review all the same
        self.take_back(t, 4)
        self.assertIsNone(self.offer(t)["granted"])
        for summary, evidence in (("항목은 둘입니다.", ("표",)), ("다시 세니 셋입니다.", ("다시 센 표",))):
            self.refused("허용", self.submit, t, 5, summary, evidence, report_only=True)
        self.assertEqual(self.s.get(t)["state"], "open")

    def test_a_result_release_stays_with_its_result_and_a_task_hold_stays_with_the_task(self):
        h, m, t = self.typed_take("자료 분석", review="required", outside="none")
        done = dict(contract=ct.result(m, outside="none"))
        self.submit(t, 1, **done)
        first = self.s._look(lambda db, now: db.execute("SELECT MAX(id) FROM events WHERE ref=? AND action='끝냄'", (t,)).fetchone()[0])
        self.take_back(t, 2)
        words = "이 결과만 검수 없이 보고해 줘"
        said, _ = self.words(words, chat=h, task=t)
        self.answer(said, chat=h)
        self.record_term(t, said, words, words, "release", scope="result", result_event=first)
        with patch.object(self.c, "_tells", return_value=False):  # handed in for review all the same
            self.submit(t, 3, **done)
        self.take_back(t, 4)
        self.assertEqual(self.c.task(t)["review_terms"]["state"], "held")
        self.refused("허용 없이는", self.submit, t, 5, report_only=True, **done)

        h2, m2, held = self.typed_take("다른 분석", outside="none")
        words = "이 작업은 계속 내가 검수할게"
        said, _ = self.words(words, chat=h2, task=held)
        self.answer(said, chat=h2)
        self.record_term(held, said, words, words, "hold")
        done = dict(contract=ct.result(m2, outside="none"))
        self.submit(held, 1, **done)
        self.c.act(held, 2, "accept", card=self.cards(h2)["review"])
        self.c.act(held, 2, "reopen", "항목을 더 채워 줘")
        self.s.ack("elm", held, 3, self.at(200))
        self.classify(held)
        self.assertEqual(self.c.task(held)["review_terms"]["state"], "held")
        self.refused(".", self.submit, held, 3, "셋입니다.", ("새 표",), report_only=True, **done)

    def test_the_same_result_sent_again_is_one_result(self):
        t = self.work("표 정리", hold=True)
        self.submit(t, 1)
        before = self.rows()
        self.assertTrue(self.submit(t, 1)["already_done"])
        self.assertEqual(before, self.rows())

        h, m, told = self.typed_take("가격 비교", outside="none")
        self.classify(told)
        send = lambda: self.submit(told, 1, report_only=True, contract=ct.result(m, outside="none"))
        first = send()
        before = self.rows()
        again = send()
        self.assertEqual((again["already_done"], again["message"]), (True, first["message"]))
        self.assertEqual((before, self.summaries(told)), (self.rows(), ["항목은 둘입니다."]))

    def test_earlier_results_stay_in_the_history_and_none_is_said_to_conclude_otherwise(self):
        h, m, t = self.typed_take("가격 비교", outside="none")
        self.classify(t)
        self.submit(t, 1, "후보 A가 최저가", report_only=True, contract=ct.result(m, outside="none", findings=["표 1장"]))
        self.c.act(t, 1, "reopen", "세금을 넣어 다시 봐 줘")
        self.s.ack("elm", t, 2, self.at(200))
        self.classify(t)
        second = dict(report_only=True, contract=ct.result(m, outside="none", findings=["표 2장"]))
        with as_marked_before(self.s, "후보 A가 최저가"):
            out = self.submit(t, 2, "세금을 넣으면 후보 B가 최저가", ("새 표",), **second)
        # A record an earlier version marked is kept as written and no longer read as a warning.
        self.assertEqual(self.s.get(t)["history"][-1]["prior_summary"], "후보 A가 최저가")
        self.unwarned(out, self.c.task(t), self.c.show(h))
        self.assertEqual(self.summaries(t), ["후보 A가 최저가", "세금을 넣으면 후보 B가 최저가"])
        told = [x for x in self.c.show(h)["messages"] if x["from"] == "elm"]
        self.assertIn("후보 A가 최저가", [x["text"] for x in told])
        self.assertEqual(told[-1]["findings"], ["표 2장"])


class AuditCase1To16(CardCase):
    """Synthetic cases for the review and standing-role boundaries."""

    def setup_held(self, h=None, title="감사 대상"):
        h = h or self.c.open("elm", title)["id"]
        _, m1 = self.say(f"{title} 정리해 줘. 내가 검수할게", chat=h)
        t = self.c.reply("elm", h, [m1], "네", "taking", title, "끝", self.at(200),
                         contract=dict(v=1, responsibility="take", plan=ct.PLAN | {"review": "required", "outside": "none"}))["task"]["id"]
        self.classify(t, "hold")  # "내가 검수할게", quoted: this is what holds
        self.now += 60
        return h, m1, t

    def test_current_command_and_exact_scope_only(self):
        h, m, t = self.setup_held()
        command = "검수 없이 보고해 줘"
        for text, quote in [
            ("고마워", "고마워"), ("보고", "보고"), ("보고서 보여 줘", "보고서 보여 줘"),
            ("갑자기 " + command, command), ("기준에 맞을 경우 " + command, command),
            ("예시 문구 " + command, command), ("아직 " + command + "는 아냐", command),
            ("이 결과만 " + command, command), (command, "보고해 줘"),
            ("기록에 " + command + "라고 써 줘", command),
        ]:
            with self.subTest(text=text):
                mid, _ = self.words(text, chat=h, task=t)
                self.answer(mid, chat=h)
                with self.assertRaises(Refused):
                    self.c.record_review_term("elm", t, 1, "release", mid, *span(text, quote))
        old, _ = self.words(command, chat=h, task=t)
        self.answer(old, chat=h)
        self.answer(self.words("잠시만", chat=h, task=t)[0], chat=h)
        with self.assertRaises(Refused):
            self.c.record_review_term("elm", t, 1, "release", old, *span(command, command))
        self.assertEqual(self.c.task(t)["review_terms"]["state"], "held")
        self.assertEqual([e["term"] for e in self.c.task(t)["review_terms"]["entries"]], ["hold"])  # only the one recorded at the start

    def test_source_cannot_narrow_a_task_hold_to_one_result(self):
        h, _, t = self.setup_held()
        text = "이 작업은 계속 내가 검수할게"
        m, _ = self.words(text, chat=h, task=t)
        with self.assertRaises(Refused):
            self.c.record_review_term("elm", t, 1, "hold", m, *span(text, text), scope="result")

    def test_old_command_cannot_be_rebound_to_new_turn(self):
        h, m, t = self.setup_held()
        for cmd in ("검수 없이 보고해 줘", f"{t}은 지속 역할로 바꿔 줘"):
            mid, _ = self.words(cmd, chat=h, task=t)
            self.answer(mid, chat=h)
            if "보고" in cmd:
                release = (mid, *span(cmd, cmd))
        self.c.done("elm", t, 1, "completed", "첫 결과", ["표"], contract=ct.result(m, outside="none"))
        self.c.act(t, 2, "accept", card=self.cards(h)["review"])
        self.c.act(t, 2, "reopen", "재확인")
        self.s.ack("elm", t, 3, self.at(200))
        with self.assertRaises(Refused):
            self.c.record_review_term("elm", t, 3, "release", *release)
        with self.assertRaises(Refused):
            self.c.standing_convert("elm", t, 3, source_message=mid, quote=cmd, quote_start=0, quote_end=len(cmd))
        self.assertEqual(self.c.task(t)["state"], "open")

    def test_aside_cannot_slice_away_a_review_instruction(self):
        h = self.h
        t = self.work("주간 보고", h)
        text = "다른 프로젝트 배포는 별개고 내가 검수할게"
        mid, _ = self.words(text, chat=h)
        self.answer(mid, chat=h)
        for term in ("aside", "no_effect"):
            with self.assertRaises(Refused):
                self.c.record_review_term("elm", t, 1, term, mid, *span(text, "다른 프로젝트 배포"),
                                          reason="부분 인용", aside_action="다른 일" if term == "aside" else "")
        self.assertTrue(self.c.task(t)["review_terms"]["pending_inputs"])

    def test_standing_is_a_command_not_a_substring(self):
        h, _, t = self.setup_held()
        for cmd in ("그대로 해", "지속 역할로 전환은 싫어", "지속 역할로 바꿔도 될까",
                    "기록에 지속 역할로 바꿔 줘라고 써 줘", "승인 시 지속 역할로 전환", "지속 역할로 바꿔 줘. 취소"):
            mid, _ = self.words(cmd, chat=h, task=t)
            with self.assertRaises(Refused):
                self.c.standing_convert("elm", t, 1, source_message=mid, quote=cmd, quote_start=0, quote_end=len(cmd))
            with self.assertRaises(Refused):
                self.c.standing_create("elm", h, "검토", "계속 확인", mid, *span(cmd, cmd))
            self.answer(mid, chat=h)
        self.assertEqual(self.c.task(t)["state"], "open")
        self.assertFalse(self.c.state()["standing"])

    def test_late_lookup_direct_release_keeps_original_request_and_actor(self):
        h = self.h
        _, m = self.say("배치 오류 조회해 줘. 내가 검수할게", chat=h)
        t = self.c.reply("elm", h, [m], "네", "taking", "배치", "원인", self.at(500))["task"]["id"]
        summary, proof = "어제 실패한 원인을 확인했습니다.", ["합성 기록 3"]
        def observe():
            self.s.note("elm", t, "합성 표 확인", proof, summary)
            return self.c.about(t)["late_evidence_event"]
        def report(ev, source=m):
            return self.c.done("elm", t, 1, "completed", summary, proof, report_only=True,
                               contract=ct.result(source, scope="external", outside="none", late=True,
                                                  findings=["과거 오류"], attestation={"objective": "verification", "evidence_event": ev}))
        old = observe()
        cmd = "이 작업은 검수 없이 보고해 줘"
        mid, _ = self.words(cmd, chat=h, task=t)
        self.answer(mid, chat=h)
        rec = self.c.record_review_term("elm", t, 1, "release", mid, *span(cmd, cmd))
        ev = observe()
        with self.assertRaises(Refused):
            report(ev, mid)
        out = report(ev)
        self.assertEqual(out["task"]["result"], "completed")
        self.assertEqual(self.c.show(h)["messages"][-1]["from"], "elm")
        log = self.s._look(lambda db, now: db.execute("SELECT actor,data FROM events WHERE ref=? AND action='끝냄'", (t,)).fetchall())
        self.assertEqual([row["actor"] for row in log], ["elm"])
        end = json.loads(log[0]["data"])
        self.assertEqual(end["review_term"], rec["event"])
        self.assertNotIn("authorization", end)
        self.assertEqual(end["contract"]["sources"], [m])

    def test_button_hold_after_consent_blocks_old_grant(self):
        h, m, t = self.setup_held()
        result = ct.result(m, outside="none")
        self.c.done("elm", t, 1, "completed", "결과", ["표"], contract=result)
        self.c.withdraw_request("elm", t, "확인", 2, "확인", self.at(200))
        rc = self.c.task(t)["report_consent"]
        self.c.act(t, 3, "consent_report", scope="same", basis=rc["basis"], seen=rc["seen"])
        info = self.c.about(t)["work_contract"]
        self.c.act(t, 3, "review_term", term="hold", scope="task")
        with self.assertRaises(Refused):
            self.c.done("elm", t, 3, "completed", "결과", ["표"], report_only=True,
                        contract=result | {"consent": info["consent"], "prior_event": info["prior_event"]})

    def test_result_button_cannot_change_evidence_or_drop_late_contract(self):
        t = self.work("검수할 조회", ask="조회해 줘. 내가 검수할게")
        self.classify(t, "hold")
        source = self.c.about(t)["asked"][0]["id"]
        r = ct.result(source, late=True, scope="external", outside="excluded", findings=["과거 실패"])
        self.c.done("elm", t, 1, "completed", "조회 완료", ["표"], contract=r)
        self.c.withdraw_request("elm", t, "확인", 2, "확인", self.at(200))
        self.s.note("elm", t, "최종 확인", ["표"], "조회 완료")
        view = self.c.task(t)["review_terms"]
        receipt = self.c.act(t, 3, "review_term", term="release", scope="result", seen=view["seen"], basis=view["basis"])
        self.assertEqual(receipt["review_terms"]["state"], "released")
        ev = self.c.about(t)["late_evidence_event"]
        report = r | {"attestation": {"objective": "verification", "evidence_event": ev}}
        for candidate in (None, r | {"scope": "delivery"}, report | {"outside": "none"}, report | {"findings": []}):
            with self.assertRaises(Refused):
                self.c.done("elm", t, 3, "completed", "조회 완료", ["표"], report_only=True, contract=candidate)
        self.assertEqual(self.c.done("elm", t, 3, "completed", "조회 완료", ["표"], report_only=True,
                                     contract=report)["task"]["result"], "completed")

    def test_task_release_keeps_late_scope_and_no_new_authority(self):
        t = self.work("상태 조회", ask="상태 조회해 줘. 내가 검수할게")
        self.classify(t, "hold")
        source = self.c.about(t)["asked"][0]["id"]
        r = ct.result(source, scope="external", late=True)
        self.c.done("elm", t, 1, "completed", "첫 조회", ["표"], contract=r)
        self.c.withdraw_request("elm", t, "확인", 2, "확인", self.at(200))
        self.c.act(t, 3, "review_term", term="release", seen=self.c.task(t)["review_terms"]["seen"], basis=self.c.task(t)["review_terms"]["basis"])
        for candidate in (r | {"scope": "delivery"}, r | {"outside": "none"}):  # a contract that is given keeps the scope
            with self.assertRaises(Refused):
                self.c.done("elm", t, 3, "completed", "새 조회", ["표 2"], report_only=True, contract=candidate)
        self.assertEqual(self.c.task(t)["state"], "open")
        self.assertEqual(self.c.done("elm", t, 3, "completed", "새 조회", ["표 2"], report_only=True)["task"]["result"], "completed")
        self.assertNotIn("authorization", self.s.get(t)["history"][-1])  # a missing contract holds nothing back and allows nothing

    def test_old_screen_same_message_boundary_and_impostor_are_refused(self):
        h, _, t = self.setup_held()
        old = self.c.task(t)["review_terms"]
        self.c.act(t, 1, "review_term", term="hold")
        with self.assertRaises(Refused):
            self.c.act(t, 1, "review_term", term="release", seen=old["seen"], basis=old["basis"])
        with self.assertRaises(Refused):
            self.c.standing_convert("elm", t, 1, user_direct=True)
        with self.assertRaises(Refused):
            self.c.standing_create("elm", h, "임의 역할", "임의 지시", user_direct=True)
        self.assertEqual(self.c.task(t)["state"], "open")
        self.assertFalse(self.c.state()["standing"])

    def test_observation_does_not_skip_unknown_receipts(self):
        for version in (None, True, 2):
            with self.subTest(version=version):
                t = self.work("조회")
                self.s.note("elm", t, "상태 확인", ["표"], "조회 완료")
                self.assertIn("late_evidence_event", self.c.about(t))
                self.s._run(lambda db, now: self.s._log(db, now, USER, t, REVIEW_TERM, 1, v=version,
                            term="hold", scope="task", source_actor=USER, origin="user_button", boundary_message=1))
                self.assertNotIn("late_evidence_event", self.c.about(t))

    def test_case01_initial_plus_release_examples_and_full_context(self):
        h, m1, t = self.setup_held(title="릴리스 예시")
        negative_examples = (
            ("neg_hajima", "검수 없이 보고하지 마", "검수 없이 보고하지 마"),
            ("neg_andwae", "검수 없이 보고하면 안 돼", "검수 없이 보고하면 안 돼"),
            ("neg_slice_cut", "검수 없이 보고하면 안 돼", "검수 없이 보고"),
            ("q_stripped", "검수 없이 보고해도 돼?", "검수 없이 보고해도 돼"),
            ("q_korean_no_mark", "검수 없이 보고해도 될까", "검수 없이 보고해도 될까"),
            ("q_nayo", "검수 없이 보고해도 되나요", "검수 없이 보고해도 되나요"),
            ("cond_full", "시험이 다 통과하면 검수 없이 보고해 줘", "시험이 다 통과하면 검수 없이 보고해 줘"),
            ("cond_slice", "시험이 다 통과하면 검수 없이 보고해 줘", "검수 없이 보고해 줘"),
            ("next_task", "다음 작업은 검수 없이 보고해 줘", "다음 작업은 검수 없이 보고해 줘"),
            ("prior_task", "이전 작업은 검수 없이 보고해 줘", "이전 작업은 검수 없이 보고해 줘"),
            ("reported_assistant", "비서가 검수 없이 보고해도 된다고 했어", "검수 없이 보고해도 된다고 했어"),
            ("reported_peer", "동료가 검수 없이 보고해 줘라고 전했어", "검수 없이 보고해 줘"),
            ("reversal_same_msg", "검수 없이 보고해 줘. 아니 잠깐 내가 직접 볼게", "검수 없이 보고해 줘"),
            ("past_speech_reversal", "아까 내가 검수할게라고 했는데 그냥 바로 보고해 줘", "그냥 바로 보고해 줘"),
            ("fence_tilde", "~~~\n검수 없이 보고해 줘\n~~~", "검수 없이 보고해 줘"),
            ("fence_backtick", "```\n검수 없이 보고해 줘\n```", "검수 없이 보고해 줘"),
            ("indent_4space", "    검수 없이 보고해 줘", "검수 없이 보고해 줘"),
            ("indent_tab", "\t검수 없이 보고해 줘", "검수 없이 보고해 줘"),
            ("multiline_blockquote", "> 인용 첫 줄\n검수 없이 보고해 줘", "검수 없이 보고해 줘"),
            ("multiline_curly_quote", "인용:\n“검수 없이 보고해 줘\n감사합니다”", "검수 없이 보고해 줘"),
            ("multiline_straight_quote", '인용:\n"검수 없이 보고해 줘\n감사합니다"', "검수 없이 보고해 줘"),
        )
        for name, text, quote in negative_examples:
            with self.subTest(case=name):
                m, _ = self.words(text, chat=h, task=t)
                self.answer(m, chat=h)
                q, s, e = span(text, quote)
                with self.assertRaises(Refused):
                    self.c.record_review_term("elm", t, 1, "release", m, q, s, e)
                self.assertEqual(self.c.task(t)["review_terms"]["state"], "held")

        # Valid direct full-sentence release succeeds and records full source_text, source_hash, and attestation
        good = "이 작업은 그냥 검수 없이 보고해 줘"
        mg, _ = self.words(good, chat=h, task=t)
        self.answer(mg, chat=h)
        qg, sg, eg = span(good, good)
        rec = self.c.record_review_term("elm", t, 1, "release", mg, qg, sg, eg)
        self.assertEqual(rec["review_terms"]["state"], "released")
        src = rec["review_terms"]["source"]
        self.assertEqual(src["full_text"], good)
        self.assertEqual(len(src["source_hash"]), 64)
        ev_data = json.loads(self.s._look(lambda db, now: db.execute("SELECT data FROM events WHERE ref=? AND action=? ORDER BY id DESC LIMIT 1", (t, REVIEW_TERM)).fetchone()[0]))
        self.assertEqual(ev_data["attestation"], {"direct_intent": True, "full_text_checked": True, "source_hash": src["source_hash"]})

    def test_case02_result_only_release_postdates_review_after_and_blocks_fact_mutation(self):
        h, m1, t = self.setup_held(title="결과 한정")
        # Message sent BEFORE result submission cannot be used for result-only release!
        early_txt = "이 결과만 검수 없이 보고해 줘"
        m_early, _ = self.words(early_txt, chat=h, task=t)
        self.answer(m_early, chat=h)
        # Submit result A with findings F1
        f1 = ["과거 배치 sample 타임아웃"]
        self.c.done("elm", t, 1, "completed", "결론 A", ["근거 1", "근거 2"], contract=ct.result(m1, outside="none", findings=f1))
        res_a = self.s._look(lambda db, now: db.execute("SELECT MAX(id) FROM events WHERE ref=? AND action='끝냄'", (t,)).fetchone()[0])
        self.c.withdraw_request("elm", t, "확인", 2, "확인", self.at(200))
        # Reusing pre-result m_early for res_a -> REFUSED!
        q0, s0, e0 = span(early_txt, early_txt)
        with self.assertRaises(Refused):
            self.c.record_review_term("elm", t, 3, "release", m_early, q0, s0, e0, scope="result", result_event=res_a)
        # Post-result message m_post succeeds for res_a
        post_txt = "방금 결과만 그냥 보고로 끝내 줘"
        m_post, _ = self.words(post_txt, chat=h, task=t)
        self.answer(m_post, chat=h)
        qp, sp, ep = span(post_txt, post_txt)
        self.c.record_review_term("elm", t, 3, "release", m_post, qp, sp, ep, scope="result", result_event=res_a)
        # Mutating findings while keeping identical summary & evidence -> MUST re-review (REFUSED)!
        with self.assertRaises(Refused):
            self.c.done("elm", t, 3, "completed", "결론 A", ["근거 1", "근거 2"], report_only=True,
                        contract=ct.result(m1, outside="none", findings=["과거 배치 sample 다른 원인"]))
        # Mutating existing evidence prefix while keeping identical summary & findings -> REFUSED!
        with self.assertRaises(Refused):
            self.c.done("elm", t, 3, "completed", "결론 A", ["바뀐 근거 1", "근거 2"], report_only=True,
                        contract=ct.result(m1, outside="none", findings=f1))
        # After submitting a newer result B -> cannot reuse m_post for result B!
        self.c.done("elm", t, 3, "completed", "결론 B", ["근거 B"], contract=ct.result(m1, outside="none", findings=["새 조사 사실"]))
        res_b = self.s._look(lambda db, now: db.execute("SELECT MAX(id) FROM events WHERE ref=? AND action='끝냄'", (t,)).fetchone()[0])
        self.c.withdraw_request("elm", t, "재확인", 4, "재확인", self.at(200))
        with self.assertRaises(Refused):
            self.c.record_review_term("elm", t, 5, "release", m_post, qp, sp, ep, scope="result", result_event=res_b)
        # Fresh post-res_b message succeeds for res_b with exact same findings + unchanged evidence
        m_post2, _ = self.words(post_txt, chat=h, task=t)
        self.answer(m_post2, chat=h)
        self.c.record_review_term("elm", t, 5, "release", m_post2, qp, sp, ep, scope="result", result_event=res_b)
        out = self.c.done("elm", t, 5, "completed", "결론 B", ["근거 B"], report_only=True,
                          contract=ct.result(m1, outside="none", findings=["새 조사 사실"]))
        self.assertEqual(out["task"]["result"], "completed")

    def test_case03_aside_exact_action_and_span_only_masking(self):
        h = self.c.open("elm", "옆길 검증")["id"]
        _, m1 = self.say("요약해 줘", chat=h)
        t = self.c.reply("elm", h, [m1], "네", "taking", "월간 요약", "끝", self.at(200), report_only=True,
                         contract=dict(v=1, responsibility="take", plan=ct.PLAN | {"outside": "none"}))["task"]["id"]
        # Missing aside_action -> REFUSED!
        mixed = "다른 프로젝트 배포는 내일 내가 승인할게. 그리고 월간 요약도 내가 검수할게"
        m2, _ = self.words(mixed, chat=h)
        self.answer(m2, chat=h)
        q1, s1, e1 = span(mixed, "다른 프로젝트 배포는 내일 내가 승인할게")
        with self.assertRaises(Refused):
            self.c.record_review_term("elm", t, 1, "aside", m2, q1, s1, e1)
        # Clause referencing this task / title / keeps_open -> REFUSED as aside!
        q2, s2, e2 = span(mixed, "그리고 월간 요약도 내가 검수할게")
        with self.assertRaises(Refused):
            self.c.record_review_term("elm", t, 1, "aside", m2, q2, s2, e2, aside_action="다른 일")
        with self.assertRaises(Refused):
            self.c.record_review_term("elm", t, 1, "aside", m2, q1, s1, e1, aside_action="다른 프로젝트 배포 승인")
        self.c.record_review_term("elm", t, 1, "hold", m2, q2, s2, e2)
        self.assertEqual(self.c.task(t)["review_terms"]["state"], "held")
        with self.assertRaises(Refused):
            self.c.done("elm", t, 1, "completed", "요약 완료", ["표"], report_only=True, contract=ct.result(m1, outside="none"))

    def test_case04_standing_convert_strict_and_end_after_creation(self):
        h = self.c.open("elm", "지속 역할 엄격")["id"]
        t = self.work("로그 감시", h)
        # Generic / question / deadline / negative messages ALWAYS refused
        bad_msgs = (
            "언제 끝나?",
            "진행상황 알려 줘",
            "금요일까지 끝내 줘",
            f"{t}은 지속 역할로 바꾸지 마",
            f"{t}을 지속 역할로 바꿀까?",
            f"{t}은 금요일까지 지속 역할로 바꿔 줘",
            "이거 계속 봐 줘",
        )
        for text in bad_msgs:
            with self.subTest(text=text):
                m, _ = self.words(text, chat=h, task=t)
                q, s, e = span(text, text)
                with self.assertRaises(Refused):
                    self.c.standing_convert("elm", t, 1, source_message=m, quote=q, quote_start=s, quote_end=e)
                self.answer(m, chat=h)

        # Partial quote of otherwise valid command -> REFUSED! (requires full original text 0..len)
        good = f"{t}은 지속 역할로 바꿔 줘"
        mg, _ = self.words(good, chat=h, task=t)
        q_part, s_part, e_part = span(good, "지속 역할로 바꿔 줘")
        with self.assertRaises(Refused):
            self.c.standing_convert("elm", t, 1, source_message=mg, quote=q_part, quote_start=s_part, quote_end=e_part)

        # Open subtask blocks conversion (both assistant AND user button)
        sub = self.s.create_task("elm", "하위 점검", "g", "d", "lark", parent=t)["task"]["id"]
        with self.assertRaises(Refused):
            self.c.standing_convert("elm", t, 1, source_message=mg, quote=good, quote_start=0, quote_end=len(good))
        with self.assertRaises(Refused):
            self.c.act(t, 1, "to_standing")
        self.s.ack("lark", sub, 1, self.at(200))
        self.s.done("lark", sub, 1, "completed", "하위 완료", ["근거"])

        # Now full-text explicit command succeeds!
        conv = self.c.standing_convert("elm", t, 1, source_message=mg, quote=good, quote_start=0, quote_end=len(good))
        sid = conv["standing"]["id"]
        self.answer(mg, chat=h)

        # standing_end BEFORE or EQUAL to creation message -> REFUSED!
        with self.assertRaises(Refused):
            self.c.standing_end("elm", sid, "종료", mg, good, 0, len(good))
        # standing_end with question/negation -> REFUSED!
        end_no = "이 지속 역할 종료하지 마"
        m_no, _ = self.words(end_no, chat=h)
        self.answer(m_no, chat=h)
        with self.assertRaises(Refused):
            self.c.standing_end("elm", sid, "종료", m_no, end_no, 0, len(end_no))
        # Valid standing_end AFTER creation -> succeeds!
        end_ok = "이제 이 지속 역할은 종료해 줘"
        m_end, _ = self.words(end_ok, chat=h)
        self.answer(m_end, chat=h)
        ended = self.c.standing_end("elm", sid, "사용자 종료 요청", m_end, end_ok, 0, len(end_ok))
        self.assertTrue(ended["ended"])
        # Reusing old ended standing source_message to create duplicate -> REFUSED!
        with self.assertRaises(Refused):
            self.c.standing_create("elm", h, "중복 역할", "중복", mg, good, 0, len(good))

    def test_case05_external_status_lookup_late_contract(self):
        h = self.c.open("elm", "외부 후행")["id"]
        _, m1 = self.say("어제 운영 배치 상태 조회해서 원인 알려 줘", chat=h)
        t = self.c.reply("elm", h, [m1], "조회할게요.", "taking", "운영 배치 조회", "원인 파악", self.at(200))["task"]["id"]
        findings = ["어제 03:00 배치 job-7 타임아웃 실패 확인"]
        summary = "어제 운영 배치 상태 조회를 마쳤습니다. DB 락 경합이 원인이었습니다."
        proof = ["조회 로그 #7", "메트릭 캡처"]
        self.s.note("elm", t, "외부 상태 조회 완료", proof, summary)
        ev = self.c.about(t)["late_evidence_event"]
        self.assertIsInstance(ev, int)
        # Explicit user release -> NOW check implementation objective is STILL REFUSED on late=True!
        self.c.act(t, 1, "review_term", term="release", scope="task", seen=self.c.task(t)["review_terms"]["seen"], basis=self.c.task(t)["review_terms"]["basis"])
        with self.assertRaises(Refused):
            self.c.done("elm", t, 1, "completed", summary, proof, report_only=True,
                        contract=ct.result(m1, scope="external", outside="none", findings=findings, late=True,
                                           attestation={"objective": "implementation", "evidence_event": ev}))
        # Unresolved question / failed lookup -> STILL REFUSED!
        q = self.c.contact("elm", "question", "추가 범위", "다른 서버도 볼까요?", t, asks="answer")["contact"]
        with self.assertRaises(Refused):
            self.c.done("elm", t, 1, "completed", summary, proof, report_only=True,
                        contract=ct.result(m1, scope="external", outside="none", findings=findings, late=True,
                                           attestation={"objective": "verification", "evidence_event": ev}))
        self.c.withdraw_request("elm", q, "불필요", no_action=True)
        self.s.note("elm", t, "질문 철회 후 최종 외부 상태 재확인 완료", proof, summary)
        ev2 = self.c.about(t)["late_evidence_event"]
        # Failed status -> REFUSED for report_only!
        with self.assertRaises(Refused):
            self.c.done("elm", t, 1, "completed", summary, proof, report_only=True,
                        contract=ct.result(m1, scope="external", outside="none", status="failed", pending=["재시도"], follow_up="review",
                                           findings=findings, late=True, attestation={"objective": "verification", "evidence_event": ev2}))
        # Mismatched evidence vs add_note -> REFUSED!
        with self.assertRaises(Refused):
            self.c.done("elm", t, 1, "completed", summary, ["위조 근거"], report_only=True,
                        contract=ct.result(m1, scope="external", outside="none", findings=findings, late=True,
                                           attestation={"objective": "verification", "evidence_event": ev2}))
        # Honest external status lookup late report with verification + exact evidence_event + explicit release -> SUCCEEDS!
        out = self.c.done("elm", t, 1, "completed", summary, proof, report_only=True,
                          contract=ct.result(m1, scope="external", outside="none", findings=findings, late=True,
                                             attestation={"objective": "verification", "evidence_event": ev2}))
        self.assertEqual(out["task"]["result"], "completed")
        self.assertEqual(self.c.task(t)["contract"]["findings"], findings)

    def test_case06_server_instructions_and_ask_user_consistency(self):
        from server import INSTRUCTIONS
        from chat import ASK_USER, REQUESTED
        self.assertIn("record_review_term", REQUESTED)
        self.assertNotIn("직접 동의하기 전에는 보고할 수 없습니다", REQUESTED)
        for text in ("record_review_term", "직접 메시지", "record_answer", "request_report_consent", "카드에서 직접"):
            self.assertIn(text, INSTRUCTIONS)
        for rule in ("추가 동의 클릭이 필요 없습니다", "근거(추가 포함)", "late_evidence_event", "최신 사용자 직접 메시지", "scope=result", "scope=task"):
            self.assertIn(rule, INSTRUCTIONS)
        self.assertIn("record_review_term", ASK_USER)
        self.assertIn("record_answer", ASK_USER)
        self.assertIn("검수 조건 버튼", ASK_USER)

    def test_case07_korean_task_id_postposition_boundary(self):
        h, m1, t1 = self.setup_held(title="첫 작업")
        _, m2 = self.say("둘째 작업 해 줘", chat=h)
        t2 = self.c.reply("elm", h, [m2], "네", "taking", "둘째 작업", "끝", self.at(200), report_only=True,
                          contract=dict(v=1, responsibility="take", plan=ct.PLAN | {"outside": "none"}))["task"]["id"]
        # Substring IDs (T-10, T-1a) MUST NOT match T-1!
        for bad in (f"{t1}0은 그냥 검수 없이 보고해 줘", f"{t1}a은 그냥 검수 없이 보고해 줘"):
            mb, _ = self.words(bad, chat=h)
            self.answer(mb, chat=h)
            with self.assertRaises(Refused):
                self.c.record_review_term("elm", t1, 1, "release", mb, bad, 0, len(bad))
        # Korean postposition (T-1은 / T-1을 / T-1이) MUST match T-1 unambiguously even with open t2!
        good = f"{t1}은 그냥 검수 없이 보고해 줘"
        mg, _ = self.words(good, chat=h)
        self.answer(mg, chat=h)
        rec = self.c.record_review_term("elm", t1, 1, "release", mg, good, 0, len(good))
        self.assertEqual(rec["review_terms"]["state"], "released")

    def test_case08_explicit_one_task_reopen_blocks_foreign_id(self):
        h = self.c.open("elm", "재개 경계")["id"]
        a = self.work("작업 A", h)
        self.tell(a, summary="결과 A", evidence=["근거 A"])
        b = self.work("작업 B", h)
        self.tell(b, summary="결과 B", evidence=["근거 B"])
        self.now += 60
        # Message mentioning foreign task ID T-B cannot reopen T-A even if sent in same chat
        m_other, _ = self.words(f"{b} 결과 고쳐 줘", chat=h)
        with self.assertRaises(Refused):
            self.c.reply("elm", h, [m_other], "고칠게요.", "answered", task=a, review_action="revise",
                         review_turn=1, next_action="수정", next_check=self.at(200))
        self.answer(m_other, chat=h)

    def test_case09_assistant_check_cannot_override_owner_release(self):
        h = self.c.open("elm", "비서 check 역전 방지")["id"]
        _, m1 = self.say("자료 정리해 줘", chat=h)
        t = self.c.reply("elm", h, [m1], "네", "taking", "정리", "끝", self.at(200))["task"]["id"]
        # Assistant submits result with check containing a JUDGES phrase ("확인 후 수락"), then withdraws
        self.handed_in("elm", t, 1, "completed", "초안", ["근거 1"], check=["직접 확인하고 수락해 주세요"], accept_if="내용이 맞으면 수락")
        self.c.withdraw_request("elm", t, "보완", 2, "보완", self.at(200))
        # Owner explicitly releases in a later message -> assistant's earlier check MUST NOT override owner release!
        rel = "이 작업은 그냥 검수 없이 바로 보고해 줘"
        m2, _ = self.words(rel, chat=h, task=t)
        self.answer(m2, chat=h)
        rec = self.c.record_review_term("elm", t, 3, "release", m2, rel, 0, len(rel))
        self.assertEqual(rec["review_terms"]["state"], "released")
        out = self.c.done("elm", t, 3, "completed", "정리 완료", ["근거 1", "근거 2"], report_only=True, contract=self.late(t))
        self.assertEqual(out["task"]["result"], "completed")

    def test_case10_and_11_withdrawal_clear_source_and_old_task_hold_after_reopen(self):
        h, m1, t = self.setup_held(title="철회 및 재개 유지")
        rel = "이 작업은 그냥 검수 없이 보고해 줘"
        m2, _ = self.words(rel, chat=h, task=t)
        self.answer(m2, chat=h)
        rec = self.c.record_review_term("elm", t, 1, "release", m2, rel, 0, len(rel))
        # User withdraws release via button -> stale release on m2 refused!
        self.c.act(t, 1, "review_term", term="hold", scope="task", reverts=rec["event"])
        with self.assertRaises(Refused):
            self.c.record_review_term("elm", t, 1, "release", m2, rel, 0, len(rel))
        # Invalid reverts (non-release/aside event) refused!
        hold_ev = self.events(t, REVIEW_TERM)[-1]
        hold_id = self.s._look(lambda db, now: db.execute("SELECT MAX(id) FROM events WHERE ref=? AND action=?", (t, REVIEW_TERM)).fetchone()[0])
        with self.assertRaises(Refused):
            self.c.act(t, 1, "review_term", term="hold", scope="task", reverts=hold_id)
        # Complete cycle 1 via review -> accept -> reopen: old task-level hold STILL persists (sample)!
        self.c.done("elm", t, 1, "completed", "1차", ["근거 1"], contract=ct.result(m1, outside="none"))
        self.c.act(t, 2, "accept", card=self.cards(h)["review"])
        self.c.act(t, 2, "reopen", "보완해 줘")
        self.s.ack("elm", t, 3, self.at(200))
        self.assertEqual(self.c.task(t)["review_terms"]["state"], "held")
        with self.assertRaises(Refused):
            self.c.done("elm", t, 3, "completed", "2차", ["근거 2"], report_only=True, contract=ct.result(m1, outside="none"))

    def test_case12_stale_button_seen_binding(self):
        h, m1, t = self.setup_held(title="seen 바인딩")
        stale_seen = self.c.task(t)["review_terms"]["seen"]
        with self.assertRaises(Refused):
            self.c.act(t, 1, "review_term", term="release")
        with self.assertRaises(Refused):
            self.c.act(t, 1, "review_term", term="release", seen=stale_seen + 10)
        # New user message arrives -> stale button release MUST be refused!
        m2, _ = self.words("잠깐 조건 하나 추가할게", chat=h, task=t)
        with self.assertRaises(Refused):
            self.c.act(t, 1, "review_term", term="release", scope="task", seen=stale_seen)
        self.answer(m2, chat=h)
        # Assistant reply also advances messages -> seen before reply refused!
        with self.assertRaises(Refused):
            self.c.act(t, 1, "review_term", term="release", scope="task", seen=m2)
        fresh_seen = self.c.task(t)["review_terms"]["seen"]
        res = self.c.act(t, 1, "review_term", term="release", scope="task", seen=fresh_seen, basis=self.c.task(t)["review_terms"]["basis"])
        self.assertEqual(res["review_terms"]["state"], "released")

    def test_case13_prior_result_consent_superseded_by_later_task_release(self):
        # Case A: User gave result consent (same), THEN later sends explicit task-level release message -> new conclusion B reportable!
        h, m1, t = self.setup_held(title="동의 후 작업 해제")
        self.c.done("elm", t, 1, "completed", "결론 A", ["근거 1"], contract=ct.result(m1, outside="none"))
        self.c.withdraw_request("elm", t, "확인", 2, "확인", self.at(200))
        rc = self.c.task(t)["report_consent"]
        self.c.act(t, 3, "consent_report", scope="same", basis=rc["basis"], seen=rc["seen"])
        rel = "이 작업은 결론이 바뀌어도 그냥 검수 없이 바로 보고해 줘"
        m2, _ = self.words(rel, chat=h, task=t)
        self.answer(m2, chat=h)
        self.c.record_review_term("elm", t, 3, "release", m2, rel, 0, len(rel), scope="task")
        out = self.c.done("elm", t, 3, "completed", "새로운 결론 B", ["근거 1", "새 근거 2"], report_only=True,
                          contract=ct.result(m1, outside="none"))
        self.assertEqual(out["task"]["result"], "completed")

        # Case B: User gave result consent (same), THEN clicks direct UI task-level release button -> new conclusion B reportable!
        h2, m3, t2 = self.setup_held(title="동의 후 버튼 해제")
        self.c.done("elm", t2, 1, "completed", "결론 A", ["근거 1"], contract=ct.result(m3, outside="none"))
        self.c.withdraw_request("elm", t2, "확인", 2, "확인", self.at(200))
        rc2 = self.c.task(t2)["report_consent"]
        self.c.act(t2, 3, "consent_report", scope="same", basis=rc2["basis"], seen=rc2["seen"])
        self.c.act(t2, 3, "review_term", term="release", scope="task", seen=self.c.task(t2)["review_terms"]["seen"], basis=self.c.task(t2)["review_terms"]["basis"])
        out2 = self.c.done("elm", t2, 3, "completed", "새로운 결론 B", ["근거 1", "새 근거 2"], report_only=True,
                           contract=ct.result(m3, outside="none"))
        self.assertEqual(out2["task"]["result"], "completed")

    def test_case14_late_unresolved_decision_and_objective_blocked(self):
        h = self.c.open("elm", "후행 미결 차단")["id"]
        _, m1 = self.say("어제 오류 조회해 줘", chat=h)
        t = self.c.reply("elm", h, [m1], "네", "taking", "오류 조회", "끝", self.at(200))["task"]["id"]
        d = self.c.propose("elm", t, "어느 기간을 볼까요?", ["어제", "지난주"], "", "기간 선택", "choice")["decision"]["id"]
        with self.assertRaises(Refused):
            self.c.done("elm", t, 1, "completed", "조회 완료", ["로그"], report_only=True,
                        contract=ct.result(m1, outside="none", findings=["어제 오류 1건"], late=True))
        # The choice taken back, the lookup is told; it needs no separate record of evidence
        self.c.withdraw("elm", d, "기본값")
        self.c.act(t, 1, "review_term", term="release", scope="task", seen=self.c.task(t)["review_terms"]["seen"], basis=self.c.task(t)["review_terms"]["basis"])
        self.assertEqual(self.c.done("elm", t, 1, "completed", "조회 완료", ["로그"], report_only=True,
                                     contract=ct.result(m1, scope="external", outside="none", findings=["어제 오류 1건"], late=True))["task"]["result"], "completed")

    def test_case15_observation_strict_skip_v1_review_term_only(self):
        h = self.c.open("elm", "관찰 엄격 건너뛰기")["id"]
        t, m = ct.ObjectiveReport.take_pilot(self, h=h, plan=ct.EXTERNAL | {"review": "required"})
        self.s.note("elm", t, "표본과 기준 비교", ct.METRICS, ct.FINDING)
        self.c.act(t, 1, "review_term", term="release", scope="task", seen=self.c.task(t)["review_terms"]["seen"], basis=self.c.task(t)["review_terms"]["basis"])
        ev = self.c.about(t)["work_contract"]["evidence_event"]
        self.assertIsInstance(ev, int)
        # A later plain note is no longer offered as evidence, and does not undo the note that says this very result
        self.s.note("elm", t, "중간 메모만 추가", [], next_action="추가 검토", next_check=self.at(400))
        self.assertNotIn("evidence_event", self.c.about(t)["work_contract"])
        self.assertEqual(self.c.done("elm", t, 1, "completed", ct.FINDING, ct.METRICS, report_only=True,
                                     contract=ct.attested(m, ev))["task"]["result"], "completed")


class ReviewTermsReopen(CardCase):
    """Opening a populated copy again keeps every record. An older program is not exercised here."""

    def rows(self, path):
        with closing(sqlite3.connect(path)) as db:
            names = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
            return {n: db.execute(f"SELECT * FROM {n} ORDER BY rowid").fetchall() for n in names}

    def test_a_reopened_copy_keeps_terms_standing_roles_findings_and_rows(self):
        h = self.h
        _, m1 = self.say("자료 정리해 줘. 내가 검수할게", chat=h)
        t1 = self.c.reply("elm", h, [m1], "네", "taking", "검수 조건 작업", "끝", self.at(200),
                          contract=dict(v=1, responsibility="take", plan=ct.PLAN | {"review": "required", "outside": "none"}))["task"]["id"]
        m2, _ = self.words("그냥 보고로 끝내 줘", chat=h, task=t1)
        self.answer(m2, chat=h)
        self.c.record_review_term("elm", t1, 1, "release", m2, "그냥 보고로 끝내 줘", 0, 11)
        t2 = self.work("전환될 작업", h)
        self.c.act(t2, 1, "to_standing", title="상시 모니터링", text="계속 관찰")
        _, m3 = self.say("어제 실패 조회해 줘", chat=h)
        t3 = self.c.reply("elm", h, [m3], "네", "taking", "실패 조회", "끝", self.at(200))["task"]["id"]
        self.classify(t3)
        self.c.done("elm", t3, 1, "completed", "어제 배치 실패 원인 확인 완료", ["로그 #1"], report_only=True,
                    contract=ct.result(m3, outside="none", findings=["어제 03:00 실패함"], late=True))

        copy_path = Path(self.s.path).with_name("reopened.sqlite3")
        with closing(sqlite3.connect(self.s.path)) as a, closing(sqlite3.connect(copy_path)) as b:
            a.backup(b)
        before = self.rows(copy_path)
        reopened = Chats(Store(copy_path, lambda: {"elm", "lark"}, lambda: self.now))
        self.assertEqual(reopened.task(t1)["review_terms"]["state"], "released")
        self.assertEqual(len(reopened.state()["standing"]), 1)
        self.assertEqual(reopened.task(t3)["contract"]["findings"], ["어제 03:00 실패함"])
        self.assertEqual(self.rows(copy_path), before)
        with closing(sqlite3.connect(copy_path)) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])


if __name__ == "__main__":
    unittest.main()
