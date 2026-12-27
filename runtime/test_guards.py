import asyncio
from contextlib import closing, redirect_stdout, redirect_stderr
from io import StringIO
import json
from pathlib import Path
import re
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from mcp.server.fastmcp.exceptions import ToolError
from pydantic import ValidationError
from starlette.testclient import TestClient

import server
from test_server import register, TEST_TOKENS
import web


class Assets(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(web.KEPT))
        self.app = web.Web(None, Path(self.enterContext(tempfile.TemporaryDirectory())) / "missing")
        self.client = self.enterContext(TestClient(self.app, follow_redirects=False))

    def test_only_the_exact_query_is_immutable(self):
        for path, (content, _, query) in web.KEPT.items():
            url = path + "?" + query.decode()
            with self.subTest(path=path):
                private = path in getattr(web, "OWNERS", set())
                if private:
                    for address in (url, path):
                        denied = self.client.get(address)
                        self.assertEqual((denied.status_code, denied.headers["cache-control"]), (303, "no-store"))
                with patch.object(self.app, "_logged_in", return_value=True):
                    exact = self.client.get(url)
                    self.assertEqual(exact.content, content)
                    visibility = "private" if private else "public"
                    self.assertEqual(exact.headers["cache-control"], visibility + ", max-age=31536000, immutable")
                    for bad in (path, path + "?v=", url[:-1], url + "&x=1", url + "&" + query.decode(),
                                url.replace("?v=", "?%76="), path + "?v=wrong"):
                        response = self.client.get(bad)
                        self.assertEqual((response.status_code, response.content), (200, content))
                        self.assertEqual(response.headers["cache-control"], "no-store")

    def test_old_html_revalidation_and_rollback(self):
        with patch.object(self.app, "_logged_in", return_value=True):
            page = self.client.get("/")
        self.assertEqual(page.headers["cache-control"], "no-store")
        old = re.search(r'/ui\.js\?v=[a-f0-9]{12}', page.text)[0]
        first = self.client.get(old)
        self.assertIn("immutable", first.headers["cache-control"])
        new = web.keep("/ui.js", b"second", "text/javascript")
        self.assertNotEqual(old, new)
        # Simulate cache eviction or forced revalidation of a page's old URL.
        def reload(url, expected):
            r = self.client.get(url, headers={"Cache-Control": "no-cache", "If-None-Match": '"previous"'})
            self.assertEqual((r.status_code, r.content, r.headers["cache-control"]), (200, expected, "no-store"))
        reload(old, b"second")
        self.assertIn("immutable", self.client.get(new).headers["cache-control"])
        self.assertEqual(web.keep("/ui.js", first.content, "text/javascript"), old)
        reload(new, first.content)
        restored = self.client.get(old)
        self.assertEqual(restored.content, first.content)
        self.assertIn("immutable", restored.headers["cache-control"])


def refusal(name):
    return f"Error executing tool {name}: 지원하지 않는 인자가 있어 실행하지 않았습니다."


class Arguments(unittest.TestCase):
    def test_omitted_contracts_and_message_id_bounds_survive_strict_validation(self):
        tools = server.build(None, None, None)._tool_manager
        calls = {
            "open_chat": {},
            "change_chat": dict(chat="H-1"),
            "contact_user": dict(kind="notice", about="example", text="example"),
            "reply": dict(chat="H-1", messages=[1], result="answered"),
            "create_task": dict(title="x", goal="g", done_when="d", worker="elm"),
            "done": dict(task="T-1", turn=1, outcome="completed", summary="x"),
            "settle_warning": dict(message=1, seen=1, how="done", reason="x"),
        }
        for name, args in calls.items():
            with self.subTest(name=name):
                validate = tools.get_tool(name).fn_metadata.arg_model.model_validate
                self.assertIsNone(validate(args).contract)
                with self.assertRaises(ValidationError):
                    validate(dict(args, contract=None))
        for name, field in (("create_task", "user_messages"), ("reply", "messages"), ("settle_warning", "said")):
            validate = tools.get_tool(name).fn_metadata.arg_model.model_validate
            for ident in (0, 1, (1 << 63) - 1, 1 << 63):
                with self.subTest(name=name, ident=ident):
                    args = calls[name] | {field: ident if field == "said" else [ident]}
                    if 0 < ident < 1 << 63:
                        validate(args)
                    else:
                        with self.assertRaises(ValidationError):
                            validate(args)

    def test_synthetic_count_only_once_per_call_with_extras(self):
        target = Mock()
        target.contact.return_value = {}
        tool = server.build(target, target, target)._tool_manager.get_tool("contact_user")
        ctx = SimpleNamespace(request_context=SimpleNamespace(request=SimpleNamespace(scope={"assistant": "elm"})))
        question = dict(kind="question", text="example", about="example")
        count = 0
        output = StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            for fields in ({}, {"kind": "invalid"}, {"asks": "permission", "ref": "T-1"},
                           {"ask": "permission"}, {"x": None, "y": False}):
                try:
                    asyncio.run(tool.run(question | fields, context=ctx))
                except ToolError as error:
                    count += str(error) == refusal("contact_user")
        self.assertEqual((count, target.contact.call_count, output.getvalue()), (2, 2, ""))
        self.assertEqual(target.contact.call_args.kwargs["asks"], "permission")

    def test_sdk_native_and_dispatch_reject_before_call(self):
        target = Mock()
        mcp = server.build(target, target, target)
        ctx = SimpleNamespace(request_context=SimpleNamespace(request=SimpleNamespace(scope={"assistant": "elm"})))
        for tool in mcp._tool_manager.list_tools():
            with self.subTest(name=tool.name):
                for run in (tool.run({"ctx": None}, context=ctx), mcp.call_tool(tool.name, {"unknown": False})):
                    with self.assertRaises(ToolError) as caught:
                        asyncio.run(run)
                    self.assertEqual(str(caught.exception), refusal(tool.name))
        self.assertEqual(target.mock_calls, [])

    def test_wire_rejections_are_constant_and_leave_no_trace_in_store(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        register(folder, TEST_TOKENS)
        with patch.object(server.Hooks, "start", autospec=True) as start:
            app = server.make_app(folder, ["testserver"])
            client = self.enterContext(TestClient(app))
        bell = start.call_args.args[0].bell

        def call(name, args):
            response = client.post("/mcp", json={"jsonrpc": "2.0", "id": 9, "method": "tools/call",
                                   "params": {"name": name, "arguments": args}},
                                   headers={"Authorization": "Bearer " + TEST_TOKENS["elm"],
                                            "Accept": "application/json, text/event-stream"})
            self.assertEqual(response.status_code, 200)
            return response.json()["result"]

        def dump():
            with closing(sqlite3.connect(folder / "handoff.sqlite3")) as db:
                return list(db.iterdump())

        question = dict(kind="question", text="example", about="example")
        def ok(name, args):
            result = call(name, args)
            self.assertFalse(result["isError"], result)
            return json.loads(result["content"][0]["text"])

        branch = ok("open_chat", {"title": "example"})["id"]
        task = ok("create_task", dict(title="example", goal="goal", done_when="done", worker="elm",
                                      next_check="2099-01-01T09:00:00Z"))["task"]["id"]
        permission = dict(question, about="permission", asks="permission", ref=task)
        choice = dict(task=task, title="x", options=["a", "b"], reason="why", kind="permission", effects=["grant", "deny"])
        self.assertTrue(bell.is_set())
        bell.clear()
        step = dict(do="add", text="example")
        change = dict(chat=branch, version=0, reason="example", changes=[step])
        wrong = [step, dict(step, private_field="private_value")]
        before = dump()
        for name, args in (
            ("contact_user", dict(permission, ask="permission")),
            ("contact_user", dict(question, private_field="private_value", another=None)),
            ("propose_decision", dict(choice, kinds="permission")),
            ("done", dict(task=task, turn=1, outcome="completed", summary="x", report_only=True,
                          evidence=["example"], contract={"v": 1, "review": "report"})),
            ("change_steps", dict(change, changes=wrong)),
            ("change_steps", dict(change, changes=json.dumps(wrong))),
        ):
            result = call(name, args)
            self.assertEqual(result, {"isError": True, "content": [{"type": "text", "text": refusal(name)}]})
            self.assertEqual(dump(), before)
            self.assertFalse(bell.is_set())
        # A call the store itself refuses has settled overdue watches first, so it still rings.
        self.assertTrue(call("change_steps", dict(change, version=7))["isError"])
        self.assertTrue(bell.is_set())
        bell.clear()
        self.assertTrue(ok("contact_user", permission)["proceed"])
        self.assertTrue(bell.is_set())
        bell.clear()
        self.assertTrue(ok("propose_decision", choice)["created"])
        self.assertTrue(bell.is_set())
        self.assertTrue(ok("contact_user", question)["proceed"])
        self.assertEqual(ok("change_steps", change)["version"], 1)
