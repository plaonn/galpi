"""End-to-end tests driving the real galpi MCP stdio server subprocess."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from galpi.trial import StdioMcpClient, run_local_trial


class GalpiMcpEndToEndTest(unittest.TestCase):
    def test_mcp_protocol_handshake_and_error_handling(self) -> None:
        with tempfile.TemporaryDirectory(prefix="galpi-mcp-e2e-") as tmp:
            db_path = Path(tmp) / "mcp.db"
            with StdioMcpClient(db_path) as mcp:
                tools = mcp.list_tools()
                names = {t["name"] for t in tools}
                self.assertEqual(
                    names,
                    {
                        "work_upsert",
                        "work_transition",
                        "works_list",
                        "thread_open",
                        "thread_link",
                        "message_post",
                        "messages_ack",
                        "decision_upsert",
                        "context_get",
                        "evidence_get",
                    },
                )
                # Unknown tool returns structured tool error (not server crash)
                err_payload, is_err = mcp.call_tool("nonexistent_tool", {})
                self.assertTrue(is_err)
                self.assertEqual(err_payload["error"], "ValidationError")

                # Unexpected argument returns structured ValidationError
                err_arg, is_err_arg = mcp.call_tool("works_list", {"unexpected_flag": True})
                self.assertTrue(is_err_arg)
                self.assertEqual(err_arg["error"], "ValidationError")

                # Posting without valid thread_id returns structured NotFoundError
                err_post, is_err_post = mcp.call_tool(
                    "message_post",
                    {"thread_id": "thr_does_not_exist", "role": "user", "content": "hi"},
                )
                self.assertTrue(is_err_post)
                self.assertEqual(err_post["error"], "NotFoundError")

                # Unknown JSON-RPC method returns -32601
                with self.assertRaises(RuntimeError) as ctx:
                    mcp.request("unknown/method", {})
                self.assertIn("-32601", str(ctx.exception))

                # Server remains healthy after errors
                ping = mcp.request("ping", {})
                self.assertEqual(ping, {})

    def test_full_interleaved_ab_local_trial_passes_all_checks(self) -> None:
        result = run_local_trial()
        self.assertFalse(result["is_real_dot_verification"])
        self.assertTrue(result["all_checks_passed"], json.dumps(result, ensure_ascii=False, indent=2))

        checks = result["checks"]
        self.assertEqual(checks["cross_context_zero"]["work_b_leaks_in_work_a"], 0)
        self.assertEqual(checks["cross_context_zero"]["work_a_leaks_in_work_b"], 0)
        self.assertEqual(checks["cross_context_zero"]["completed_history_leaks_in_a2"], 0)
        self.assertEqual(checks["cross_context_zero"]["completed_history_leaks_in_b2"], 0)
        self.assertTrue(checks["retry_restart_and_ack"]["preserved_across_server_restart"])
        self.assertTrue(checks["retry_restart_and_ack"]["concurrent_message_preserved_after_prior_ack"])
        self.assertTrue(checks["conversation_without_work_then_link"]["passed"])
        self.assertTrue(checks["work_without_conversation"]["passed"])
        self.assertTrue(checks["unresolved_before_user_acceptance"]["active_after_submit"])
        self.assertFalse(checks["unresolved_before_user_acceptance"]["active_after_accept"])

        # Default compact context must be substantially smaller than the full raw corpus
        m = result["measurements"]
        self.assertLess(
            m["default_context_work_a_turn"]["chars"],
            m["raw_corpus_all_works"]["chars"],
        )
        self.assertLess(
            m["default_context_work_b_turn"]["chars"],
            m["raw_corpus_all_works"]["chars"],
        )
        self.assertLess(m["ratio_work_a_default_vs_all_raw_chars"], 0.25)
        self.assertLess(m["ratio_work_b_default_vs_all_raw_chars"], 0.25)


if __name__ == "__main__":
    unittest.main()
