"""Isolated local A/B trial harness driving the real galpi MCP stdio server."""

from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from .store import GalpiStore


class StdioMcpClient:
    """Minimal JSON-RPC 2.0 MCP client communicating over stdio with a real subprocess."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = str(db_path)
        self._next_id = 1
        self._proc: subprocess.Popen[str] | None = None

    def start(self) -> dict[str, Any]:
        env = os.environ.copy()
        src_dir = str(Path(__file__).resolve().parents[1])
        existing_pythonpath = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = f"{src_dir}:{existing_pythonpath}" if existing_pythonpath else src_dir

        self._proc = subprocess.Popen(
            [sys.executable, "-m", "galpi.mcp_server", "--db", self.db_path],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            env=env,
        )
        init_res = self.request(
            "initialize",
            {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "galpi-local-trial", "version": "0.1.0"},
            },
        )
        self.notify("notifications/initialized", {})
        return init_res

    def close(self) -> None:
        if self._proc is None:
            return
        try:
            if self._proc.stdin and not self._proc.stdin.closed:
                self._proc.stdin.close()
            self._proc.wait(timeout=5)
        finally:
            if self._proc.stdout and not self._proc.stdout.closed:
                self._proc.stdout.close()
            if self._proc.stderr and not self._proc.stderr.closed:
                self._proc.stderr.close()
            self._proc = None

    def __enter__(self) -> "StdioMcpClient":
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def notify(self, method: str, params: dict[str, Any]) -> None:
        assert self._proc is not None and self._proc.stdin is not None
        frame = {"jsonrpc": "2.0", "method": method, "params": params}
        self._proc.stdin.write(json.dumps(frame, ensure_ascii=False) + "\n")
        self._proc.stdin.flush()

    def request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        assert self._proc is not None and self._proc.stdin is not None and self._proc.stdout is not None
        req_id = self._next_id
        self._next_id += 1
        frame: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            frame["params"] = params
        self._proc.stdin.write(json.dumps(frame, ensure_ascii=False) + "\n")
        self._proc.stdin.flush()

        line = self._proc.stdout.readline()
        if not line:
            stderr = self._proc.stderr.read() if self._proc.stderr else ""
            raise RuntimeError(f"MCP server closed stdout unexpectedly. stderr={stderr!r}")
        resp = json.loads(line)
        if "error" in resp:
            raise RuntimeError(f"JSON-RPC error: {resp['error']}")
        return resp["result"]

    def list_tools(self) -> list[dict[str, Any]]:
        return self.request("tools/list", {})["tools"]

    def call_tool(self, name: str, arguments: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        result = self.request("tools/call", {"name": name, "arguments": arguments})
        payload = result["structuredContent"]
        return payload, bool(result.get("isError", False))

    def call_ok(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        payload, is_error = self.call_tool(name, arguments)
        if is_error:
            raise AssertionError(f"MCP tool {name} returned error: {payload}")
        return payload


def measure_payload(payload: Any) -> dict[str, Any]:
    """Measure local JSON payload size and heuristic token estimates (NOT real Dot tokens)."""
    serialized = json.dumps(payload, ensure_ascii=False)
    chars = len(serialized)
    utf8_bytes = len(serialized.encode("utf-8"))
    # Explicit heuristic range: ASCII-like ~4 chars/token vs Korean-dense ~2 chars/token.
    return {
        "utf8_bytes": utf8_bytes,
        "chars": chars,
        "est_tokens_low_ascii_heuristic": math.ceil(chars / 4),
        "est_tokens_high_ko_heuristic": math.ceil(chars / 2),
    }


def _contains_any(payload: Any, markers: list[str]) -> list[str]:
    text = json.dumps(payload, ensure_ascii=False)
    return [m for m in markers if m in text]


def run_local_trial(db_path: Path | None = None) -> dict[str, Any]:
    """Run synthetic interleaved A/B scenario over real MCP stdio calls and return metrics."""
    temp_dir: tempfile.TemporaryDirectory[str] | None = None
    if db_path is None:
        temp_dir = tempfile.TemporaryDirectory(prefix="galpi-trial-")
        resolved_db = Path(temp_dir.name) / "galpi-trial.db"
    else:
        resolved_db = Path(db_path)
        if resolved_db.exists():
            resolved_db.unlink()

    checks: dict[str, dict[str, Any]] = {}
    canaries_a = [
        "CANARY_A_SCOPE_01",
        "CANARY_A_HIST_02",
        "CANARY_A_THREAD2_03",
        "CANARY_A_DECISION_04",
    ]
    canaries_b = [
        "CANARY_B_SCOPE_01",
        "CANARY_B_HIST_02",
        "CANARY_B_THREAD2_03",
        "CANARY_B_DECISION_04",
    ]

    try:
        with StdioMcpClient(resolved_db) as mcp:
            tools = mcp.list_tools()
            tool_names = [t["name"] for t in tools]

            # 1) Create Work A and Work B
            work_a = mcp.call_ok(
                "work_upsert",
                {
                    "work_id": "wrk_alpha",
                    "title": "작업 A: 정산 배치 지연 원인 정리",
                    "summary": "야간 정산 배치의 재시도 지연을 분석하고 완화안을 정리한다. CANARY_A_SCOPE_01",
                    "next_action": "스레드 A2의 새 로그 확인 후 완화안 초안 제출",
                    "open_questions": ["배치 재시도 간격을 30초로 줄여도 외부 API 제한에 걸리지 않는가?"],
                },
            )
            work_b = mcp.call_ok(
                "work_upsert",
                {
                    "work_id": "wrk_beta",
                    "title": "작업 B: 가족 여행 숙소 비교",
                    "summary": "가을 가족 여행 숙소 후보 3곳의 취소 규정과 교통편을 비교한다. CANARY_B_SCOPE_01",
                    "next_action": "후보 2번 숙소의 조식 포함 여부 확인",
                    "open_questions": ["체크인 전날 무료 취소 조건이 필요한가?"],
                },
            )

            # 2) Multi-thread per work (A1, A2 for Work A; B1, B2 for Work B)
            thr_a1 = mcp.call_ok(
                "thread_open",
                {"thread_id": "thr_a1", "work_id": work_a["work_id"], "title": "A-초기 원인 조사"},
            )
            thr_a2 = mcp.call_ok(
                "thread_open",
                {"thread_id": "thr_a2", "work_id": work_a["work_id"], "title": "A-완화안 세부 논의"},
            )
            thr_b1 = mcp.call_ok(
                "thread_open",
                {"thread_id": "thr_b1", "work_id": work_b["work_id"], "title": "B-후보 1차 정리"},
            )
            thr_b2 = mcp.call_ok(
                "thread_open",
                {"thread_id": "thr_b2", "work_id": work_b["work_id"], "title": "B-예약 조건 확인"},
            )

            # 3) Populate long completed (acked) historical conversations across A1, A2, B1, B2
            a1_history_msgs: list[str] = []
            b1_history_msgs: list[str] = []
            for turn in range(1, 9):
                m_a = mcp.call_ok(
                    "message_post",
                    {
                        "thread_id": thr_a1["thread_id"],
                        "role": "user" if turn % 2 else "assistant",
                        "content": (
                            f"[A1 과거 대화 #{turn}] CANARY_A_HIST_02 정산 배치 로그 구간 {turn}번 점검 결과: "
                            "재시도 백오프가 지수적으로 증가해 4번째 시도에서 8분 이상 대기했고, "
                            "이미 처리 확인된 완료 대화이므로 다음 요청 기본 맥락에는 올릴 필요가 없다."
                        ),
                    },
                )
                a1_history_msgs.append(m_a["message_id"])

                m_b = mcp.call_ok(
                    "message_post",
                    {
                        "thread_id": thr_b1["thread_id"],
                        "role": "user" if turn % 2 else "assistant",
                        "content": (
                            f"[B1 과거 대화 #{turn}] CANARY_B_HIST_02 숙소 후보 #{turn} 상세 메모: "
                            "역에서 도보 12분, 주차 가능, 유아용 침대 대여 가능, 후기 요약 및 가격 변동 내역 포함. "
                            "완료된 과거 탐색 대화이므로 기본 맥락에 반복 주입하지 않는다."
                        ),
                    },
                )
                b1_history_msgs.append(m_b["message_id"])

            for turn in range(1, 5):
                mcp.call_ok(
                    "message_post",
                    {
                        "thread_id": thr_a2["thread_id"],
                        "role": "user" if turn % 2 else "assistant",
                        "content": (
                            f"[A2 과거 대화 #{turn}] CANARY_A_THREAD2_03 완화안 초안 비교 메모: "
                            "고정 30초 재시도 vs 지터 포함 45초 재시도 시뮬레이션 수치와 과거 코멘트."
                        ),
                    },
                )
                mcp.call_ok(
                    "message_post",
                    {
                        "thread_id": thr_b2["thread_id"],
                        "role": "user" if turn % 2 else "assistant",
                        "content": (
                            f"[B2 과거 대화 #{turn}] CANARY_B_THREAD2_03 체크인 시간과 환불 수수료 규정 원문 인용."
                        ),
                    },
                )

            # Ack all completed historical turns across A1, A2, B1, B2
            mcp.call_ok("messages_ack", {"thread_id": "thr_a1", "upto_seq": 8})
            mcp.call_ok("messages_ack", {"thread_id": "thr_a2", "upto_seq": 4})
            mcp.call_ok("messages_ack", {"thread_id": "thr_b1", "upto_seq": 8})
            mcp.call_ok("messages_ack", {"thread_id": "thr_b2", "upto_seq": 4})

            # 4) Record decision checkpoints (single record -> detail vs 1-line)
            dec_a = mcp.call_ok(
                "decision_upsert",
                {
                    "decision_id": "dec_a_retry",
                    "work_id": "wrk_alpha",
                    "thread_id": "thr_a1",
                    "title": "재시도 상한 정책",
                    "status": "approved",
                    "summary": "최대 백오프 60초·지터 적용으로 제한 (CANARY_A_DECISION_04)",
                    "rationale": (
                        "장문 근거: 과거 8분 대기 구간이 야간 마감 창을 넘겨 연쇄 지연을 만들었음. "
                        "외부 API 분당 제한은 60초 캡 + 지터로 충분히 여유가 있음을 스레드 A1에서 확인."
                    ),
                    "options": ["무제한 지수 백오프 유지", "60초 상한 + 지터", "고정 15초 재시도"],
                    "source_message_ids": [a1_history_msgs[0], a1_history_msgs[1]],
                    "decided_by": "user",
                },
            )
            dec_a_proposed = mcp.call_ok(
                "decision_upsert",
                {
                    "decision_id": "dec_a_alert",
                    "work_id": "wrk_alpha",
                    "thread_id": "thr_a2",
                    "title": "알림 임계값 조정",
                    "status": "proposed",
                    "summary": "연속 3회 실패 시 알림 발송 검토 중",
                    "rationale": "미승인 후보안이므로 기본 작업 맥락의 승인된 결정 목록에는 포함되지 않아야 함.",
                },
            )
            dec_b = mcp.call_ok(
                "decision_upsert",
                {
                    "decision_id": "dec_b_budget",
                    "work_id": "wrk_beta",
                    "thread_id": "thr_b1",
                    "title": "1박 예산 상한",
                    "status": "approved",
                    "summary": "조식 포함 35만원 이하 유지 (CANARY_B_DECISION_04)",
                    "rationale": (
                        "장문 근거: 성수기 변동 폭과 2박 합산 비용을 고려해 35만원 상한을 넘기지 않기로 합의."
                    ),
                    "options": ["30만원 이하", "35만원 이하(조식 포함)", "45만원 이하"],
                    "source_message_ids": [b1_history_msgs[0]],
                    "decided_by": "user",
                },
            )

            # 5) Interleave fresh new messages on A2 and B2 (explicit thread routing)
            new_msg_a2 = mcp.call_ok(
                "message_post",
                {
                    "thread_id": "thr_a2",
                    "role": "user",
                    "content": "방금 확인했어. 외부 API 제한은 분당 60건이라 60초 캡이면 충분해. 초안 제출해줘.",
                },
            )
            new_msg_b2 = mcp.call_ok(
                "message_post",
                {
                    "thread_id": "thr_b2",
                    "role": "user",
                    "content": "후보 2번은 전날 무료 취소 가능하다네. 조식 포함 여부만 정리해줘.",
                },
            )

            # Interleaved context_get calls: A2 -> B2 -> A2
            ctx_a2_first = mcp.call_ok("context_get", {"thread_id": "thr_a2"})
            ctx_b2_first = mcp.call_ok("context_get", {"thread_id": "thr_b2"})
            ctx_a2_retry = mcp.call_ok("context_get", {"thread_id": "thr_a2"})

            # Verify zero cross-context contamination & no completed history leakage
            leak_b_in_a = _contains_any(ctx_a2_first, canaries_b + ["wrk_beta", "thr_b1", "thr_b2"])
            leak_a_in_b = _contains_any(ctx_b2_first, canaries_a + ["wrk_alpha", "thr_a1", "thr_a2"])
            leak_hist_in_a = _contains_any(ctx_a2_first, ["CANARY_A_HIST_02", "CANARY_A_THREAD2_03"])
            leak_hist_in_b = _contains_any(ctx_b2_first, ["CANARY_B_HIST_02", "CANARY_B_THREAD2_03"])
            leak_unapproved_in_a = "dec_a_alert" in json.dumps(ctx_a2_first, ensure_ascii=False)

            assert not leak_b_in_a, f"Work B leaked into Work A context: {leak_b_in_a}"
            assert not leak_a_in_b, f"Work A leaked into Work B context: {leak_a_in_b}"
            assert not leak_hist_in_a, f"Completed history leaked into A2 default context: {leak_hist_in_a}"
            assert not leak_hist_in_b, f"Completed history leaked into B2 default context: {leak_hist_in_b}"
            assert not leak_unapproved_in_a, "Unapproved decision leaked into approved_decisions"

            checks["cross_context_zero"] = {
                "passed": True,
                "work_b_leaks_in_work_a": len(leak_b_in_a),
                "work_a_leaks_in_work_b": len(leak_a_in_b),
                "completed_history_leaks_in_a2": len(leak_hist_in_a),
                "completed_history_leaks_in_b2": len(leak_hist_in_b),
                "unapproved_decision_leaks_in_a2": int(leak_unapproved_in_a),
            }

            # Verify single-record decision derivation (detail in conversation vs 1-line in work view)
            ctx_a1_detail = mcp.call_ok("context_get", {"thread_id": "thr_a1", "view": "thread_detail"})
            detail_card = ctx_a1_detail["thread"]["decision_cards"][0]
            work_line = ctx_a2_first["work"]["approved_decisions"][0]
            assert detail_card["decision_id"] == work_line["decision_id"] == dec_a["decision_id"]
            assert detail_card["one_line"] == work_line["one_line"]
            assert "rationale" in detail_card and "rationale" not in work_line
            checks["single_record_decision_views"] = {
                "passed": True,
                "decision_id": dec_a["decision_id"],
                "work_view_one_line": work_line["one_line"],
                "detail_has_rationale_and_sources": bool(
                    detail_card["rationale"] and detail_card["source_message_ids"]
                ),
            }

            # Verify retry preserves message before ack
            assert ctx_a2_first["thread"]["new_messages"] == ctx_a2_retry["thread"]["new_messages"]
            assert len(ctx_a2_retry["thread"]["new_messages"]) == 1
            ack_cursor_a2 = ctx_a2_first["thread"]["ack_upto_seq"]

            # Bounded evidence lookup by explicit IDs
            evidence_res = mcp.call_ok(
                "evidence_get",
                {
                    "message_ids": [a1_history_msgs[0]],
                    "decision_ids": [dec_a["decision_id"]],
                    "max_items": 5,
                },
            )
            assert len(evidence_res["messages"]) == 1
            assert evidence_res["messages"][0]["message_id"] == a1_history_msgs[0]
            assert len(evidence_res["decisions"]) == 1
            assert evidence_res["decisions"][0]["decision_id"] == dec_a["decision_id"]
            _, over_bound_error = mcp.call_tool(
                "evidence_get",
                {"message_ids": a1_history_msgs[:4], "max_items": 2},
            )
            assert over_bound_error is True
            checks["bounded_evidence_lookup"] = {
                "passed": True,
                "returned_messages": len(evidence_res["messages"]),
                "returned_decisions": len(evidence_res["decisions"]),
                "over_limit_rejected": over_bound_error,
            }

            # 6) Conversation without work -> later linked to new work
            orphan_thr = mcp.call_ok("thread_open", {"title": "카드 없이 시작한 아이디어 대화"})
            mcp.call_ok(
                "message_post",
                {
                    "thread_id": orphan_thr["thread_id"],
                    "role": "user",
                    "content": "일단 카드 없이 시작해보자. 로컬 전용 SQLite로 충분할까?",
                },
            )
            orphan_dec = mcp.call_ok(
                "decision_upsert",
                {
                    "thread_id": orphan_thr["thread_id"],
                    "title": "초기 저장소",
                    "status": "approved",
                    "summary": "로컬 SQLite 단일 파일 사용",
                    "rationale": "외부 의존성 없이 재시작 복구 검증 가능",
                },
            )
            ctx_orphan_before = mcp.call_ok("context_get", {"thread_id": orphan_thr["thread_id"]})
            assert ctx_orphan_before["work"] is None
            assert len(ctx_orphan_before["thread"]["new_messages"]) == 1
            assert len(ctx_orphan_before["thread"]["approved_decisions"]) == 1

            work_c = mcp.call_ok("work_upsert", {"title": "작업 C: 대화 후 연결된 작업"})
            link_res = mcp.call_ok(
                "thread_link", {"thread_id": orphan_thr["thread_id"], "work_id": work_c["work_id"]}
            )
            ctx_orphan_after = mcp.call_ok("context_get", {"thread_id": orphan_thr["thread_id"]})
            assert ctx_orphan_after["work"]["work_id"] == work_c["work_id"]
            assert link_res["attached_decision_count"] == 1
            assert ctx_orphan_after["work"]["approved_decisions"][0]["decision_id"] == orphan_dec["decision_id"]
            checks["conversation_without_work_then_link"] = {
                "passed": True,
                "thread_id": orphan_thr["thread_id"],
                "linked_work_id": work_c["work_id"],
                "attached_decisions": link_res["attached_decision_count"],
            }

            # 7) Work without conversation
            work_no_conv = mcp.call_ok(
                "work_upsert",
                {
                    "title": "작업 D: 대화 없는 단독 작업",
                    "next_action": "초기 체크리스트 작성",
                    "open_questions": ["담당 일정 확인"],
                },
            )
            ctx_work_only = mcp.call_ok("context_get", {"work_id": work_no_conv["work_id"]})
            assert ctx_work_only["thread"] is None
            assert ctx_work_only["work"]["linked_threads"] == []
            assert ctx_work_only["work"]["next_action"] == "초기 체크리스트 작성"
            checks["work_without_conversation"] = {
                "passed": True,
                "work_id": work_no_conv["work_id"],
                "linked_threads_count": 0,
            }

            # 8) Submit result -> remains active/unresolved until user accepts
            submitted_a = mcp.call_ok(
                "work_transition",
                {
                    "work_id": "wrk_alpha",
                    "action": "submit",
                    "summary": "60초 백오프 상한 완화안 초안 제출 완료",
                },
            )
            active_works_before_accept = mcp.call_ok("works_list", {"include_accepted": False})
            active_ids_before = [w["work_id"] for w in active_works_before_accept["works"]]
            assert submitted_a["status"] == "submitted"
            assert submitted_a["active"] is True
            assert submitted_a["awaiting_user_acceptance"] is True
            assert "wrk_alpha" in active_ids_before

            accepted_a = mcp.call_ok(
                "work_transition",
                {
                    "work_id": "wrk_alpha",
                    "action": "accept",
                    "note": "사용자 검수 수락",
                    "actor": "user",
                },
            )
            active_works_after_accept = mcp.call_ok("works_list", {"include_accepted": False})
            active_ids_after = [w["work_id"] for w in active_works_after_accept["works"]]
            assert accepted_a["status"] == "accepted"
            assert accepted_a["active"] is False
            assert accepted_a["awaiting_user_acceptance"] is False
            assert "wrk_alpha" not in active_ids_after
            checks["unresolved_before_user_acceptance"] = {
                "passed": True,
                "active_after_submit": submitted_a["active"],
                "awaiting_acceptance_after_submit": submitted_a["awaiting_user_acceptance"],
                "active_after_accept": accepted_a["active"],
            }

        # 9) Restart MCP server subprocess to verify unacked message survives restart & concurrent arrival
        with StdioMcpClient(resolved_db) as mcp_restarted:
            ctx_a2_after_restart = mcp_restarted.call_ok("context_get", {"thread_id": "thr_a2"})
            assert len(ctx_a2_after_restart["thread"]["new_messages"]) == 1
            assert ctx_a2_after_restart["thread"]["new_messages"][0]["message_id"] == new_msg_a2["message_id"]

            # Concurrent arrival before ack of previous message
            concurrent_msg = mcp_restarted.call_ok(
                "message_post",
                {
                    "thread_id": "thr_a2",
                    "role": "user",
                    "content": "추가 요청: 롤백 절차도 한 줄 적어줘.",
                },
            )
            # Ack ONLY the earlier cursor (ack_cursor_a2)
            ack_res_1 = mcp_restarted.call_ok(
                "messages_ack", {"thread_id": "thr_a2", "upto_seq": ack_cursor_a2}
            )
            ctx_a2_after_partial_ack = mcp_restarted.call_ok("context_get", {"thread_id": "thr_a2"})
            assert ack_res_1["remaining_unacked_count"] == 1
            assert len(ctx_a2_after_partial_ack["thread"]["new_messages"]) == 1
            assert (
                ctx_a2_after_partial_ack["thread"]["new_messages"][0]["message_id"]
                == concurrent_msg["message_id"]
            )

            # Ack remaining message & verify idempotent retry of ack
            ack_res_2 = mcp_restarted.call_ok(
                "messages_ack",
                {"thread_id": "thr_a2", "upto_seq": ctx_a2_after_partial_ack["thread"]["ack_upto_seq"]},
            )
            ack_res_dup = mcp_restarted.call_ok(
                "messages_ack", {"thread_id": "thr_a2", "upto_seq": ack_cursor_a2}
            )
            ctx_a2_drained = mcp_restarted.call_ok("context_get", {"thread_id": "thr_a2"})
            assert ack_res_2["remaining_unacked_count"] == 0
            assert ack_res_dup["acked_seq"] == ack_res_2["acked_seq"]
            assert ctx_a2_drained["thread"]["new_messages"] == []

            checks["retry_restart_and_ack"] = {
                "passed": True,
                "preserved_on_retry": True,
                "preserved_across_server_restart": True,
                "concurrent_message_preserved_after_prior_ack": True,
                "idempotent_out_of_order_ack": True,
                "empty_after_full_ack": True,
            }

        # 10) Measure default MCP context payloads vs full raw corpus (local JSON payloads only)
        with GalpiStore(resolved_db) as store:
            full_corpus = store.export_raw_corpus()
            work_a_corpus = store.export_raw_corpus(work_id="wrk_alpha")

        m_ctx_a2 = measure_payload(ctx_a2_first)
        m_ctx_b2 = measure_payload(ctx_b2_first)
        m_evidence = measure_payload(evidence_res)
        m_work_a_raw = measure_payload(work_a_corpus)
        m_full_raw = measure_payload(full_corpus)

        measurements = {
            "scope_note": (
                "Local MCP JSON payload size and heuristic token estimates only. "
                "NOT actual Dot total input tokens (which include system prompt, tool definitions, "
                "platform framing, and conversation state) and NOT actual Dot delivery."
            ),
            "default_context_work_a_turn": m_ctx_a2,
            "default_context_work_b_turn": m_ctx_b2,
            "targeted_evidence_1msg_1dec": m_evidence,
            "raw_corpus_work_a_only": m_work_a_raw,
            "raw_corpus_all_works": m_full_raw,
            "ratio_work_a_default_vs_all_raw_chars": round(
                m_ctx_a2["chars"] / m_full_raw["chars"], 4
            ),
            "ratio_work_b_default_vs_all_raw_chars": round(
                m_ctx_b2["chars"] / m_full_raw["chars"], 4
            ),
            "ratio_work_a_default_vs_work_a_raw_chars": round(
                m_ctx_a2["chars"] / m_work_a_raw["chars"], 4
            ),
            "reduction_pct_work_a_vs_all_raw_chars": round(
                (1.0 - m_ctx_a2["chars"] / m_full_raw["chars"]) * 100.0, 1
            ),
            "reduction_pct_work_b_vs_all_raw_chars": round(
                (1.0 - m_ctx_b2["chars"] / m_full_raw["chars"]) * 100.0, 1
            ),
        }

        return {
            "trial_kind": "isolated_local_mcp_stdio_synthetic_trial",
            "is_real_dot_verification": False,
            "mcp_tool_count": len(tool_names),
            "mcp_tools": tool_names,
            "all_checks_passed": all(c["passed"] for c in checks.values()),
            "checks": checks,
            "measurements": measurements,
            "corpus_counts": {
                "works": len(full_corpus["works"]),
                "threads": len(full_corpus["threads"]),
                "messages": len(full_corpus["messages"]),
                "decisions": len(full_corpus["decisions"]),
            },
        }
    finally:
        if temp_dir is not None:
            temp_dir.cleanup()


def format_markdown_report(result: dict[str, Any]) -> str:
    m = result["measurements"]
    c = result["checks"]
    counts = result["corpus_counts"]

    def _row(label: str, item: dict[str, Any]) -> str:
        return (
            f"| {label} | {item['utf8_bytes']:,} B | {item['chars']:,} chars | "
            f"{item['est_tokens_low_ascii_heuristic']:,} ~ {item['est_tokens_high_ko_heuristic']:,} |"
        )

    lines = [
        "# GALPI-CONTEXT-PROTOTYPE 로컬 격리 시험 결과",
        "",
        "> **주의 (검증 범위 구분)**: 이 문서는 `galpi` 로컬 SQLite + stdio MCP 서버에 합성 데이터로 수행한 **로컬 격리 시험 결과**입니다. 실제 ChatGPT Dot 연결이나 실제 Dot 전체 입력 토큰·전달 검증이 아닙니다.",
        "",
        "## 1. 시험 조건",
        "",
        f"- 시험 종류: `{result['trial_kind']}` (`is_real_dot_verification = {result['is_real_dot_verification']}`)",
        f"- MCP 인터페이스: 최소 {result['mcp_tool_count']}개 도구 (`{', '.join(result['mcp_tools'])}`)",
        f"- 합성 코퍼스 규모: 작업 {counts['works']}개, 스레드 {counts['threads']}개, 메시지 {counts['messages']}건, 결정 체크포인트 {counts['decisions']}건",
        "- 격리 경계: 임시 SQLite DB 사용, 외부 운영 시스템·운영 데이터·배포·외부 노출·토큰 발급 미접촉",
        "",
        "## 2. 검증 항목 결과",
        "",
        "| 검증 항목 | 결과 | 핵심 확인 내용 |",
        "| --- | --- | --- |",
        f"| A/B 교차 맥락 0 & 완료 대화 제외 | {'PASS' if c['cross_context_zero']['passed'] else 'FAIL'} | "
        f"A 조회 내 B 누출 {c['cross_context_zero']['work_b_leaks_in_work_a']}건, "
        f"B 조회 내 A 누출 {c['cross_context_zero']['work_a_leaks_in_work_b']}건, "
        f"완료 대화 누출 A={c['cross_context_zero']['completed_history_leaks_in_a2']}/B={c['cross_context_zero']['completed_history_leaks_in_b2']}건, "
        f"미승인 결정 누출 {c['cross_context_zero']['unapproved_decision_leaks_in_a2']}건 |",
        f"| 결정 카드 단일 기록 파생 | {'PASS' if c['single_record_decision_views']['passed'] else 'FAIL'} | "
        f"동일 `{c['single_record_decision_views']['decision_id']}`에서 대화 상세(`rationale`/`source_message_ids`)와 작업 한 줄 상태(`{c['single_record_decision_views']['work_view_one_line']}`) 동시 파생 |",
        f"| 재시도·재시작·처리 확인(ack) | {'PASS' if c['retry_restart_and_ack']['passed'] else 'FAIL'} | "
        "ack 전 재조회 및 MCP 프로세스 재시작 후 미확인 메시지 유지, 처리 중 동시 도착 메시지 보존, 중복/구 시퀀스 ack 멱등 |",
        f"| 카드 없이 대화 → 추후 작업 연결 | {'PASS' if c['conversation_without_work_then_link']['passed'] else 'FAIL'} | "
        f"미연결 스레드 `{c['conversation_without_work_then_link']['thread_id']}`에서 대화·결정 후 작업 연결 시 미소속 결정 {c['conversation_without_work_then_link']['attached_decisions']}건 승계 |",
        f"| 대화 없이 작업만 존재 | {'PASS' if c['work_without_conversation']['passed'] else 'FAIL'} | "
        f"스레드 0건 작업 `{c['work_without_conversation']['work_id']}` 기본 맥락 정상 조회 |",
        f"| 결과 제출 뒤 사용자 수락 전 활성 유지 | {'PASS' if c['unresolved_before_user_acceptance']['passed'] else 'FAIL'} | "
        f"`submit` 후 `active={c['unresolved_before_user_acceptance']['active_after_submit']}` / `awaiting_user_acceptance={c['unresolved_before_user_acceptance']['awaiting_acceptance_after_submit']}`, "
        f"`accept` 후 `active={c['unresolved_before_user_acceptance']['active_after_accept']}` |",
        f"| 근거 원문 명시 ID 제한 조회 | {'PASS' if c['bounded_evidence_lookup']['passed'] else 'FAIL'} | "
        f"요청한 메시지 {c['bounded_evidence_lookup']['returned_messages']}건·결정 {c['bounded_evidence_lookup']['returned_decisions']}건만 반환, `max_items` 초과 요청 거부 확인 |",
        "",
        "## 3. 기본 조회량 vs 원문 전체 분량 비교 (로컬 JSON 페이로드 기준)",
        "",
        "| 대상 | UTF-8 바이트 | 문자 수 | 추정 토큰 범위 (ASCII≈chars/4 ~ 한국어 밀집≈chars/2) |",
        "| --- | ---: | ---: | ---: |",
        _row("작업 A 턴 기본 `context_get`", m["default_context_work_a_turn"]),
        _row("작업 B 턴 기본 `context_get`", m["default_context_work_b_turn"]),
        _row("선택적 근거 조회 `evidence_get` (1 msg + 1 dec)", m["targeted_evidence_1msg_1dec"]),
        _row("작업 A 원문 전체 (A의 모든 스레드·메시지·결정)", m["raw_corpus_work_a_only"]),
        _row("전체 원문 코퍼스 (모든 작업·스레드·메시지·결정)", m["raw_corpus_all_works"]),
        "",
        f"- 작업 A 기본 조회량 / 전체 원문 문자 수 비율: **{m['ratio_work_a_default_vs_all_raw_chars']:.2%}** (약 **{m['reduction_pct_work_a_vs_all_raw_chars']}%** 감소, 작업 A 단독 원문 대비 {m['ratio_work_a_default_vs_work_a_raw_chars']:.2%})",
        f"- 작업 B 기본 조회량 / 전체 원문 문자 수 비율: **{m['ratio_work_b_default_vs_all_raw_chars']:.2%}** (약 **{m['reduction_pct_work_b_vs_all_raw_chars']}%** 감소)",
        "",
        "### 측정 한계 및 혼동 금지 사항",
        "",
        "- 위 수치는 **로컬 MCP 도구의 JSON 응답 페이로드 문자 수·바이트와 단순 휴리스틱 추정 토큰 범위**일 뿐입니다.",
        "- **실제 Dot 전체 입력 토큰**에는 시스템 프롬프트, MCP 도구 스키마 정의, Dot 런타임 프레이밍, 플랫폼 대화 히스토리 등이 추가되므로 위 숫자와 동일하지 않습니다.",
        "- **실제 Dot 전달·라우팅**은 이번 로컬 stdio 시험으로 검증되지 않았습니다.",
        "",
        "## 4. 실제 ChatGPT Dot 연결 제한 및 다음 확인 사항",
        "",
        "- **현재 제한**: 실제 Dot 런타임에서 로컬/원격 `galpi` MCP 서버로 연결하는 승인된 통합 경로가 아직 없으며, 외부 노출·인증 토큰 발급·운영 배포는 이번 범위에서 명시적으로 제외되어 있습니다.",
        "- **다음 확인 필요**:",
        "  1. Dot이 `galpi` MCP에 붙는 승인된 전송 경로(로컬 브리지 / 비공개 호스트 경로 / 인증 방식) 결정 및 별도 승인",
        "  2. 실제 Dot 세션에서 스레드 ID 라우팅과 `context_get` → 처리 → `messages_ack` 루프가 플랫폼 재시도·중단 시에도 유실 없이 도는지 실측",
        "  3. 실제 Dot 사용 시 플랫폼에서 관측되는 전체 입력 토큰(시스템 프롬프트 + 도구 스키마 + 대화 버퍼 포함)을 별도 계측해 로컬 페이로드 절감과 대조",
        "",
        "## 5. 정해지지 않은 동작(임의 차단 없이 열어둔 항목 · 판단 필요)",
        "",
        "1. **이미 다른 작업에 연결된 스레드의 재연결(`thread_link`)**: 현재는 허용하되, 최초 미연결 스레드 연결 시에만 미소속(`work_id=null`) 결정을 승계하고 타 작업 소속 결정은 자동 이동하지 않음. 재연결 시 기존 결정도 함께 옮길지 여부.",
        "2. **수락(`accepted`)된 작업 스레드에 후속 메시지 도착**: 현재는 메시지 저장을 막지 않고 `work.status='accepted'` 상태로 조회되게 둠. 후속 메시지 도착 시 자동 `open` 재오픈할지, 명시적 `reopen`만 허용할지 여부.",
        "3. **`open -> accepted` 직접 수락 허용 여부**: 현재는 `submit` 없이도 `accept` 가능하게 열어둠. 반드시 `submit` 단계를 거치도록 강제할지 여부.",
        "4. **명시적 `evidence_get`의 교차 작업 ID 조회**: 기본 `context_get`에서는 교차 작업 노출이 0이나, 비서가 명시 ID로 `evidence_get`을 호출할 때는 다른 작업의 ID도 출처(`work_id`, `thread_id`)와 함께 반환함. 추후 다중 비서/권한 분리 시 스코프 제한이 필요한지 여부.",
        "",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run isolated local galpi A/B MCP trial.")
    parser.add_argument("--json-out", type=Path, default=None, help="Optional path to write raw JSON result.")
    parser.add_argument("--md-out", type=Path, default=None, help="Optional path to write Markdown report.")
    args = parser.parse_args(argv)

    result = run_local_trial()
    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if args.md_out is not None:
        args.md_out.parent.mkdir(parents=True, exist_ok=True)
        args.md_out.write_text(format_markdown_report(result), encoding="utf-8")

    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["all_checks_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
