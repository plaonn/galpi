"""Unit and persistence tests for GalpiStore and single-record view derivations."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from galpi import GalpiStore, NotFoundError, ValidationError


class GalpiStoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="galpi-unit-")
        self.db_path = Path(self._tmp.name) / "test.db"
        self.store = GalpiStore(self.db_path)

    def tearDown(self) -> None:
        self.store.close()
        self._tmp.cleanup()

    def test_conversation_without_work_and_later_link_to_work(self) -> None:
        thr = self.store.thread_open(title="카드 없는 시작 대화")
        self.assertIsNone(thr["work_id"])

        msg = self.store.message_post(
            thread_id=thr["thread_id"],
            role="user",
            content="아직 작업 카드는 없지만 일단 논의 시작하자.",
        )
        self.assertIsNone(msg["work_id"])

        dec = self.store.decision_upsert(
            thread_id=thr["thread_id"],
            title="초기 범위",
            status="approved",
            summary="로컬 격리 프로토타입부터 검증",
            rationale="외부 노출 없이 빠르게 교차 맥락 0을 확인하기 위함",
            source_message_ids=[msg["message_id"]],
        )
        self.assertIsNone(dec["thread_view"]["work_id"])

        ctx_before = self.store.context_get(thread_id=thr["thread_id"])
        self.assertIsNone(ctx_before["work"])
        self.assertEqual(len(ctx_before["thread"]["new_messages"]), 1)
        self.assertEqual(len(ctx_before["thread"]["approved_decisions"]), 1)

        work = self.store.work_upsert(title="연결될 작업", next_action="테스트 작성")
        linked = self.store.thread_link(thread_id=thr["thread_id"], work_id=work["work_id"])
        self.assertIsNone(linked["previous_work_id"])
        self.assertEqual(linked["work_id"], work["work_id"])
        self.assertEqual(linked["attached_decision_count"], 1)

        ctx_after = self.store.context_get(thread_id=thr["thread_id"])
        self.assertEqual(ctx_after["work"]["work_id"], work["work_id"])
        self.assertEqual(len(ctx_after["work"]["approved_decisions"]), 1)
        self.assertEqual(ctx_after["work"]["approved_decisions"][0]["decision_id"], dec["decision_id"])

    def test_work_without_conversation(self) -> None:
        work = self.store.work_upsert(
            title="대화 없는 작업",
            summary="백로그 체크",
            next_action="요구사항 확인",
            open_questions=["우선순위 확인 필요"],
        )
        ctx = self.store.context_get(work_id=work["work_id"])
        self.assertIsNone(ctx["thread"])
        self.assertEqual(ctx["work"]["work_id"], work["work_id"])
        self.assertEqual(ctx["work"]["linked_threads"], [])
        self.assertEqual(ctx["work"]["next_action"], "요구사항 확인")
        self.assertEqual(ctx["work"]["open_questions"], ["우선순위 확인 필요"])

    def test_one_work_multiple_threads_isolated_new_messages(self) -> None:
        work = self.store.work_upsert(title="복수 대화 작업", next_action="스레드별 확인")
        t1 = self.store.thread_open(work_id=work["work_id"], title="스레드 1")
        t2 = self.store.thread_open(work_id=work["work_id"], title="스레드 2")

        self.store.message_post(thread_id=t1["thread_id"], role="user", content="ONLY_IN_T1")
        self.store.message_post(thread_id=t2["thread_id"], role="user", content="ONLY_IN_T2")

        ctx_t2 = self.store.context_get(thread_id=t2["thread_id"])
        self.assertEqual(len(ctx_t2["work"]["linked_threads"]), 2)
        self.assertEqual([m["content"] for m in ctx_t2["thread"]["new_messages"]], ["ONLY_IN_T2"])
        self.assertNotIn("ONLY_IN_T1", str(ctx_t2))

    def test_decision_detail_and_work_one_line_derived_from_same_record(self) -> None:
        work = self.store.work_upsert(title="결정 파생 검증")
        t1 = self.store.thread_open(work_id=work["work_id"], title="설계 대화")
        m1 = self.store.message_post(thread_id=t1["thread_id"], role="user", content="근거 원문 메시지")

        created = self.store.decision_upsert(
            work_id=work["work_id"],
            thread_id=t1["thread_id"],
            title="저장 포맷",
            status="approved",
            summary="SQLite 단일 파일",
            rationale="멀티 프로세스 재시작에도 ack 상태를 안전하게 유지한다.",
            options=["JSON 파일", "SQLite"],
            source_message_ids=[m1["message_id"]],
            decided_by="user",
        )
        dec_id = created["decision_id"]

        ctx_compact = self.store.context_get(thread_id=t1["thread_id"])
        ctx_detail = self.store.context_get(thread_id=t1["thread_id"], view="thread_detail")

        work_line = ctx_compact["work"]["approved_decisions"][0]
        detail_card = ctx_detail["thread"]["decision_cards"][0]
        self.assertEqual(work_line["decision_id"], dec_id)
        self.assertEqual(detail_card["decision_id"], dec_id)
        self.assertEqual(work_line["one_line"], detail_card["one_line"])
        self.assertNotIn("rationale", work_line)
        self.assertEqual(detail_card["rationale"], "멀티 프로세스 재시작에도 ack 상태를 안전하게 유지한다.")
        self.assertEqual(detail_card["source_message_ids"], [m1["message_id"]])

        # Update the single record and verify both views reflect the change immediately
        self.store.decision_upsert(
            decision_id=dec_id,
            summary="SQLite WAL 모드 단일 파일",
            rationale="동시 읽기와 재시작 안전성 확보",
        )
        ctx_compact_2 = self.store.context_get(work_id=work["work_id"])
        ev_2 = self.store.evidence_get(decision_ids=[dec_id])
        self.assertIn("WAL 모드", ctx_compact_2["work"]["approved_decisions"][0]["one_line"])
        self.assertEqual(
            ctx_compact_2["work"]["approved_decisions"][0]["one_line"],
            ev_2["decisions"][0]["one_line"],
        )
        self.assertEqual(ev_2["decisions"][0]["rationale"], "동시 읽기와 재시작 안전성 확보")

    def test_submitted_work_stays_active_until_user_accepts(self) -> None:
        work = self.store.work_upsert(title="검수 대기 작업")
        sub = self.store.work_transition(
            work_id=work["work_id"], action="submit", summary="결과 보고 제출"
        )
        self.assertEqual(sub["status"], "submitted")
        self.assertTrue(sub["active"])
        self.assertTrue(sub["awaiting_user_acceptance"])

        active_list = self.store.works_list(include_accepted=False)
        self.assertEqual([w["work_id"] for w in active_list["works"]], [work["work_id"]])

        acc = self.store.work_transition(
            work_id=work["work_id"], action="accept", note="확인 완료", actor="user"
        )
        self.assertEqual(acc["status"], "accepted")
        self.assertFalse(acc["active"])
        self.assertFalse(acc["awaiting_user_acceptance"])

        active_after = self.store.works_list(include_accepted=False)
        self.assertEqual(active_after["works"], [])
        all_after = self.store.works_list(include_accepted=True)
        self.assertEqual(len(all_after["works"]), 1)

    def test_explicit_thread_routing_and_ack_persistence_across_restart(self) -> None:
        with self.assertRaises(NotFoundError):
            self.store.message_post(thread_id="thr_missing", role="user", content="hello")

        t1 = self.store.thread_open(title="라우팅 스레드")
        m1 = self.store.message_post(
            thread_id=t1["thread_id"], role="user", content="응답 1", client_msg_id="cid-1"
        )
        m1_dup = self.store.message_post(
            thread_id=t1["thread_id"], role="user", content="응답 1", client_msg_id="cid-1"
        )
        self.assertEqual(m1["message_id"], m1_dup["message_id"])
        self.assertTrue(m1_dup["deduplicated"])

        with self.assertRaises(ValidationError):
            self.store.message_post(
                thread_id=t1["thread_id"], role="user", content="다른 본문", client_msg_id="cid-1"
            )

        # Read before ack does not lose message on retry
        ctx1 = self.store.context_get(thread_id=t1["thread_id"])
        ctx2 = self.store.context_get(thread_id=t1["thread_id"])
        self.assertEqual(ctx1["thread"]["new_messages"], ctx2["thread"]["new_messages"])
        self.assertEqual(ctx1["thread"]["ack_upto_seq"], 1)

        # Reject future seq ack (would risk dropping unseen future messages)
        with self.assertRaises(ValidationError):
            self.store.messages_ack(thread_id=t1["thread_id"], upto_seq=2)

        # Close and reopen DB (crash/restart recovery)
        self.store.close()
        self.store = GalpiStore(self.db_path)

        ctx_after_restart = self.store.context_get(thread_id=t1["thread_id"])
        self.assertEqual(len(ctx_after_restart["thread"]["new_messages"]), 1)

        # New message arrives before prior message is acked
        m2 = self.store.message_post(thread_id=t1["thread_id"], role="user", content="응답 2")
        ack1 = self.store.messages_ack(thread_id=t1["thread_id"], upto_seq=1)
        self.assertEqual(ack1["remaining_unacked_count"], 1)

        ctx_remaining = self.store.context_get(thread_id=t1["thread_id"])
        self.assertEqual([m["message_id"] for m in ctx_remaining["thread"]["new_messages"]], [m2["message_id"]])

        ack2 = self.store.messages_ack(thread_id=t1["thread_id"], upto_seq=2)
        self.assertEqual(ack2["remaining_unacked_count"], 0)
        # Re-acking older seq is idempotent and does not rewind acked_seq
        ack_old = self.store.messages_ack(thread_id=t1["thread_id"], upto_seq=1)
        self.assertEqual(ack_old["acked_seq"], 2)

    def test_context_rejects_mismatched_work_and_thread(self) -> None:
        w1 = self.store.work_upsert(title="작업 1")
        w2 = self.store.work_upsert(title="작업 2")
        t1 = self.store.thread_open(work_id=w1["work_id"], title="작업 1 스레드")

        with self.assertRaises(ValidationError):
            self.store.context_get(thread_id=t1["thread_id"], work_id=w2["work_id"])

    def test_bounded_evidence_get_explicit_ids_only(self) -> None:
        t1 = self.store.thread_open(title="근거 스레드")
        m1 = self.store.message_post(thread_id=t1["thread_id"], role="user", content="ABCDEFGHIJ")
        self.store.message_post(thread_id=t1["thread_id"], role="user", content="UNREQUESTED_SECRET")

        with self.assertRaises(ValidationError):
            self.store.evidence_get()

        with self.assertRaises(ValidationError):
            self.store.evidence_get(message_ids=[m1["message_id"], "msg_other"], max_items=1)

        res = self.store.evidence_get(
            message_ids=[m1["message_id"], "msg_nonexistent"],
            max_items=5,
            max_chars_per_item=4,
        )
        self.assertEqual(len(res["messages"]), 1)
        self.assertEqual(res["messages"][0]["content"], "ABCD")
        self.assertTrue(res["messages"][0]["truncated"])
        self.assertEqual(res["messages"][0]["original_chars"], 10)
        self.assertEqual(res["not_found_message_ids"], ["msg_nonexistent"])
        self.assertNotIn("UNREQUESTED_SECRET", str(res))

    def test_unblocked_edge_cases_relink_and_post_after_accept(self) -> None:
        w1 = self.store.work_upsert(title="원래 작업")
        w2 = self.store.work_upsert(title="이동 대상 작업")
        t1 = self.store.thread_open(work_id=w1["work_id"], title="이동 테스트 스레드")
        d1 = self.store.decision_upsert(
            work_id=w1["work_id"],
            thread_id=t1["thread_id"],
            title="원래 작업 결정",
            status="approved",
            summary="W1에 귀속된 결정",
        )

        # Re-linking an already linked thread is not arbitrarily blocked,
        # and does not silently rewrite decisions already owned by w1.
        relinked = self.store.thread_link(thread_id=t1["thread_id"], work_id=w2["work_id"])
        self.assertEqual(relinked["previous_work_id"], w1["work_id"])
        self.assertEqual(relinked["work_id"], w2["work_id"])
        self.assertEqual(relinked["attached_decision_count"], 0)
        ev = self.store.evidence_get(decision_ids=[d1["decision_id"]])
        self.assertEqual(ev["decisions"][0]["work_id"], w1["work_id"])

        # Accepting w2 does not arbitrarily block a follow-up message on its thread.
        self.store.work_transition(work_id=w2["work_id"], action="accept", note="수락")
        followup = self.store.message_post(
            thread_id=t1["thread_id"], role="user", content="수락 후 추가 질문"
        )
        ctx = self.store.context_get(thread_id=t1["thread_id"])
        self.assertEqual(ctx["work"]["status"], "accepted")
        self.assertFalse(ctx["work"]["active"])
        self.assertEqual(
            [m["message_id"] for m in ctx["thread"]["new_messages"]],
            [followup["message_id"]],
        )


if __name__ == "__main__":
    unittest.main()
