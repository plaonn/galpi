"""Synthetic tool contracts for the inbox tool_contract field, normalization, drift, and backward compatibility."""

import asyncio
from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from mcp.types import Tool

import mcp_contract
from mcp_contract import (
    CONTRACT_DIGEST_PLACEHOLDER,
    PINNED_TOOL_CONTRACT_DIGEST,
    extract_contract_digests,
    format_contract_marker,
    inbox_contract,
    normalize_tool_definitions,
    tool_definitions,
)
from server import build


def tool(name="ask", description="ask", annotations=None, text_description="question"):
    return Tool(
        name=name,
        description=description,
        inputSchema={"type": "object", "properties": {"text": {"type": "string", "description": text_description}},
                     "required": ["text"]},
        outputSchema={"type": "object"},
        annotations=annotations,
    )


class FakeHooks:
    def read_inbox(self, me):
        return {"to_receive": [], "holding": [], "me": me}


class FakeChats:
    def with_orphans(self, me, inbox):
        return inbox

    def waiting(self, me):
        return [{"chat": "H-1", "me": me}]


def ctx_for(assistant):
    scope = {"assistant": assistant}
    return SimpleNamespace(request_context=SimpleNamespace(request=SimpleNamespace(scope=scope)))


class SyntheticContracts(unittest.TestCase):
    def setUp(self):
        self.old = [tool(), tool("other", "other")]

    def test_no_change_same_identifier(self):
        self.assertEqual(inbox_contract(self.old), inbox_contract(list(reversed(self.old))))

    def test_description_change_changes_digest(self):
        new = [tool(description="ask again"), tool("other", "other")]
        self.assertNotEqual(inbox_contract(self.old)["digest"], inbox_contract(new)["digest"])

    def test_nested_schema_change_changes_digest(self):
        new = [tool(text_description="prompt"), tool("other", "other")]
        self.assertNotEqual(inbox_contract(self.old)["digest"], inbox_contract(new)["digest"])

    def test_annotation_change_changes_digest(self):
        new = [tool(annotations={"readOnlyHint": True}), tool("other", "other")]
        self.assertNotEqual(inbox_contract(self.old)["digest"], inbox_contract(new)["digest"])

    def test_added_tool_changes_tool_names_and_digest(self):
        new = self.old + [tool("third", "third")]
        self.assertEqual(inbox_contract(new)["tool_names"], ["ask", "other", "third"])
        self.assertNotEqual(inbox_contract(self.old)["digest"], inbox_contract(new)["digest"])

    def test_self_marker_value_excluded_from_cycle(self):
        a = [tool("inbox", f"읽기. {format_contract_marker('a' * 64)}"), tool("other", "other")]
        b = [tool("inbox", f"읽기. {format_contract_marker('b' * 64)}"), tool("other", "other")]
        p = [tool("inbox", f"읽기. {format_contract_marker(CONTRACT_DIGEST_PLACEHOLDER)}"), tool("other", "other")]
        self.assertEqual(inbox_contract(a)["digest"], inbox_contract(b)["digest"])
        self.assertEqual(inbox_contract(a)["digest"], inbox_contract(p)["digest"])

    def test_inbox_prose_outside_self_marker_still_changes_digest(self):
        a = [tool("inbox", f"먼저 호출하세요. {format_contract_marker('a' * 64)}"), tool("other", "other")]
        b = [tool("inbox", f"먼저 확인하세요. {format_contract_marker('a' * 64)}"), tool("other", "other")]
        self.assertNotEqual(inbox_contract(a)["digest"], inbox_contract(b)["digest"])

    def test_same_marker_in_other_tool_is_not_normalized(self):
        a = [tool("inbox", f"읽기. {format_contract_marker('a' * 64)}"),
             tool("other", f"설명. {format_contract_marker('1' * 64)}")]
        b = [tool("inbox", f"읽기. {format_contract_marker('a' * 64)}"),
             tool("other", f"설명. {format_contract_marker('2' * 64)}")]
        self.assertNotEqual(inbox_contract(a)["digest"], inbox_contract(b)["digest"])

    def test_legacy_inbox_without_marker_detected_as_stale(self):
        legacy_description = "내 차례인 일, 맡은 일, 멈춘 요청을 봅니다. 먼저 호출하세요."
        running = [tool("inbox", f"{legacy_description} {format_contract_marker('a' * 64)}"), tool("other", "other")]
        self.assertEqual(extract_contract_digests(legacy_description), [])
        self.assertNotIn(inbox_contract(running)["digest"], extract_contract_digests(legacy_description))

    def test_normalize_does_not_mutate_input(self):
        defs = tool_definitions([tool("inbox", f"읽기. {format_contract_marker('a' * 64)}")])
        before = deepcopy(defs)
        normalized = normalize_tool_definitions(defs)
        self.assertEqual(defs, before)
        self.assertIn(CONTRACT_DIGEST_PLACEHOLDER, normalized["inbox"]["description"])


class InboxBackwardCompatibility(unittest.TestCase):
    def setUp(self):
        self.server = build(None, FakeHooks(), FakeChats())
        inbox = self.server._tool_manager.get_tool("inbox").fn
        self.inbox = lambda ctx: asyncio.run(inbox(ctx))  # a registered tool is awaited: it runs on a thread
        self.ctx = ctx_for("me-1")

    def test_existing_keys_unchanged_and_contract_is_additive(self):
        result = self.inbox(self.ctx)
        self.assertEqual(result["to_receive"], [])
        self.assertEqual(result["holding"], [])
        self.assertEqual(result["me"], "me-1")
        self.assertEqual(result["chats"], [{"chat": "H-1", "me": "me-1"}])
        self.assertEqual(set(result), {"to_receive", "holding", "me", "chats", "tool_contract"})
        self.assertEqual(set(result["tool_contract"]), {"digest", "tool_names"})

    def test_contract_matches_running_tools_and_pinned_description(self):
        result = self.inbox(self.ctx)
        tools = asyncio.run(self.server.list_tools())
        by_name = {t.name: t for t in tools}
        self.assertEqual(result["tool_contract"], inbox_contract(tools))
        self.assertEqual(result["tool_contract"]["digest"], PINNED_TOOL_CONTRACT_DIGEST)
        self.assertEqual(extract_contract_digests(by_name["inbox"].description), [result["tool_contract"]["digest"]])
        self.assertIn("inbox", result["tool_contract"]["tool_names"])

    def test_registration_with_other_archive_wording_is_detected_as_stale(self):
        tools = asyncio.run(self.server.list_tools())
        change = next(t for t in tools if t.name == "change_chat")
        self.assertIn("열려 있는 하위 갈래는 그대로 남으며 보관할 수 있습니다", change.description)
        self.assertNotIn("열린 하위 갈래가 있으면", change.description)
        stale = [t.model_copy(update={"description": "열린 하위 갈래가 있으면 보관할 수 없습니다."}) if t.name == "change_chat" else t
                 for t in tools]
        self.assertNotEqual(inbox_contract(stale)["digest"], PINNED_TOOL_CONTRACT_DIGEST)

    def test_runtime_calculates_independently_and_caches(self):
        drifted_server = build(None, FakeHooks(), FakeChats())
        drifted_server._tool_manager.get_tool("get_record").description += " (drifted)"
        drifted_inbox = drifted_server._tool_manager.get_tool("inbox").fn

        with patch.object(mcp_contract, "inbox_contract", wraps=mcp_contract.inbox_contract) as spy:
            first = asyncio.run(drifted_inbox(self.ctx))
            first["tool_contract"]["tool_names"].append("mutated-by-caller")
            second = asyncio.run(drifted_inbox(self.ctx))

        self.assertEqual(spy.call_count, 1)
        self.assertNotEqual(first["tool_contract"]["digest"], PINNED_TOOL_CONTRACT_DIGEST)
        self.assertEqual(second["tool_contract"]["digest"], first["tool_contract"]["digest"])
        self.assertNotIn("mutated-by-caller", second["tool_contract"]["tool_names"])


if __name__ == "__main__":
    unittest.main()
