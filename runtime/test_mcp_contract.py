import asyncio
from copy import deepcopy
import unittest

from mcp_contract import (
    PINNED_TOOL_CONTRACT_DIGEST,
    compare,
    extract_contract_digests,
    fingerprints,
    inbox_contract,
    normalized_tool_digest,
    snapshot,
)


class Contract(unittest.TestCase):
    def test_new_archive_promises_are_absent_from_registered_schema(self):
        tools = snapshot()["tools"]
        for name, model in (("reply", "Reply"), ("contact_user", "Notice")):
            responsibility = tools[name]["inputSchema"]["$defs"][model]["properties"]["responsibility"]
            self.assertNotIn("archive", responsibility["enum"])
            self.assertIn("deliver", responsibility["enum"])

    def test_integrated_public_contract(self):
        current = snapshot()
        self.assertEqual(len(current["tools"]), 45)
        self.assertEqual(fingerprints(current), {
            "tools": "a0897be59558c68c14d58f5a3009ca6e2081e821ef38ea0a30f1fcba5ccfb080",
            "instructions": "cd6026ef64f3678f485c22c7497c1bde90ec0bc27e64d350c5ef9beaaf33aac0",
        })

    def test_pinned_digest_matches_running_normalized_contract(self):
        current = snapshot()
        expected = normalized_tool_digest(current["tools"])
        self.assertEqual(
            PINNED_TOOL_CONTRACT_DIGEST,
            expected,
            "tool definitions changed: update PINNED_TOOL_CONTRACT_DIGEST to the new normalized digest",
        )
        self.assertEqual(
            extract_contract_digests(current["tools"]["inbox"]["description"]),
            [PINNED_TOOL_CONTRACT_DIGEST],
        )

    def test_inbox_contract_reports_normalized_digest_and_tool_names(self):
        from server import build

        tools = asyncio.run(build(None, None, None).list_tools())
        contract = inbox_contract(tools)
        self.assertEqual(contract["digest"], normalized_tool_digest(snapshot()["tools"]))
        self.assertEqual(contract["digest"], PINNED_TOOL_CONTRACT_DIGEST)
        self.assertEqual(contract["tool_names"], sorted(t.name for t in tools))

    def setUp(self):
        self.old = {"instructions": "a", "tools": {"ask": {
            "description": "ask", "annotations": {"readOnlyHint": False},
            "inputSchema": {"properties": {"text": {"type": "string", "description": "question"}},
                            "required": ["text"]},
            "outputSchema": {"type": "object"},
        }}}
        self.new = deepcopy(self.old)
        self.tool = self.new["tools"]["ask"]

    def test_canonical_order_and_semantics_invisible_on_wire(self):
        self.new["tools"]["ask"] = dict(reversed(self.tool.items()))
        result = compare(self.old, self.new)
        self.assertEqual(result["old"], result["new"])
        self.assertEqual((result["class"], result["changes"]), ("unchanged", []))
        result = compare(self.old, self.new, semantics=["ask"])
        self.assertEqual(result["class"], "breaking")
        self.assertTrue(result["contract_review_required"])
        self.assertEqual(result["changes"], [{"path": ["tools", "ask"], "class": "breaking", "reason": "semantics"}])

    def test_instructions_and_schema_prose(self):
        self.new["instructions"] = "b"
        r = compare(self.old, self.new)
        self.assertEqual(r["old"]["tools"], r["new"]["tools"])
        self.assertNotEqual(r["old"]["instructions"], r["new"]["instructions"])
        self.assertEqual(r["changes"], [{"path": ["instructions"], "old": "a", "new": "b", "class": "description"}])
        self.tool["inputSchema"]["properties"]["text"]["description"] = "prompt"
        r = compare(self.old, self.new)
        self.assertEqual(r["class"], "description")
        self.assertTrue(r["contract_review_required"])
        self.assertEqual(r["changes"][1], {
            "path": ["tools", "ask", "inputSchema", "properties", "text", "description"],
            "class": "description", "old": "question", "new": "prompt"})

    def test_optional_permission_is_additive_but_needs_review(self):
        field = {"enum": ["answer", "permission"], "default": None}
        self.tool["inputSchema"]["properties"]["asks"] = field
        r = compare(self.old, self.new)
        self.assertEqual(r["class"], "additive")
        self.assertTrue(r["contract_review_required"])
        self.assertEqual(r["changes"], [{"path": ["tools", "ask", "inputSchema", "properties", "asks"],
                                         "new": field, "class": "additive"}])
        self.assertEqual(compare(self.new, self.old)["class"], "breaking")
        self.tool["inputSchema"]["required"].append("asks")
        self.assertEqual(compare(self.old, self.new)["class"], "breaking")

    def test_tools_annotations_defaults_and_output(self):
        self.new["tools"]["other"] = {"name": "other"}
        self.assertEqual(compare(self.old, self.new)["class"], "additive")
        self.assertEqual(compare(self.new, self.old)["class"], "breaking")
        self.tool["annotations"]["readOnlyHint"] = True
        self.tool["inputSchema"]["properties"]["text"]["default"] = None
        self.tool["outputSchema"]["type"] = "array"
        r = compare(self.old, self.new)
        self.assertEqual(r["class"], "breaking")
        self.assertEqual(r["changes"][:3], [
            {"path": ["tools", "ask", "annotations", "readOnlyHint"], "class": "breaking", "old": False, "new": True},
            {"path": ["tools", "ask", "inputSchema", "properties", "text", "default"], "class": "breaking", "new": None},
            {"path": ["tools", "ask", "outputSchema", "type"], "class": "breaking", "old": "object", "new": "array"},
        ])
