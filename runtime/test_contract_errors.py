"""What a refused contract call says. A caller learns what to correct in its own call and its own work, and nothing about anyone else's.

Calls go through the registered MCP tools. Everything here is made up."""
import ast
import asyncio
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
import unittest

from mcp.server.fastmcp.exceptions import ToolError

import contracts as ct
from hooks import Hooks
from server import build
from store import Refused
from test_chat import ChatCase

PLAIN = "업무 계약과 실제 기록이 다릅니다. 다시 확인해 주세요."
PLAN = dict(v=1, scope="delivery", outside="none", review="required")
ASK = "합성 검토를 부탁해"


class Messages(ChatCase):
    def setUp(self):
        super().setUp()
        self.mcp = build(self.s, Hooks(self.s, "https://x.example"), self.c)

    def call(self, tool, me="elm", **args):
        """With the arguments checked and converted as for a call that came over the wire."""
        ctx = SimpleNamespace(request_context=SimpleNamespace(request=SimpleNamespace(scope={"assistant": me})))
        try:
            return asyncio.run(self.mcp._tool_manager.call_tool(tool, args, context=ctx))
        except ToolError as error:
            raise error.__cause__

    def when(self, hours=1):
        return datetime.fromtimestamp(self.now + hours * 3600, timezone.utc).isoformat()

    def says(self, tool, **args):
        """The refusal, which must have left every record as it was."""
        before = self.rows()
        with self.assertRaises(Refused) as caught:
            self.call(tool, **args)
        self.assertEqual(before, self.rows())
        return str(caught.exception)

    def has(self, words, text):
        for word in words:
            self.assertIn(word, text)

    def register(self, message, **more):
        return dict(title="합성 일", goal="g", done_when="d", worker="elm", user_messages=[message], next_check=self.when()) | more

    def planned(self, plan=PLAN):
        _, m = self.say(ASK)
        task = self.call("create_task", **self.register(m, contract=plan))["task"]["id"]
        return task, m

    def branch(self):
        _, m = self.say("갈래를 시작할 말")
        return self.call("open_chat", message=m)["id"]

    # the three cases seen in use

    def test_purpose_with_a_naming_contract(self):
        branch = self.branch()
        aim = dict(text="합성 지향점", message=1, seen=0)
        text = self.says("change_chat", chat=branch, purpose=aim, contract=dict(v=1, source="assistant"))
        self.has(["제목을 바꿀 때만", "purpose", "contract를 빼고", "title"], text)
        text = self.says("change_chat", chat=branch, title="새 이름", contract=dict(v=1, source="excerpt"))
        self.has(['contract.source="assistant"'], text)
        self.call("change_chat", chat=branch, title="새 이름", contract=dict(v=1, source="assistant"))

    def test_scope_that_does_not_fit_the_objective(self):
        _, m = self.say(ASK)
        plan = PLAN | {"objective": "research"}
        self.has(["contract.objective", 'scope="external"', "delivery"], self.says("create_task", **self.register(m, contract=plan)))
        plan = PLAN | {"review": "report"}
        self.has(["report_only=true"], self.says("create_task", **self.register(m, contract=plan)))

    def test_reply_responsibility_and_turn(self):
        task, _ = self.planned()
        chat, m = self.say("어디까지 됐어?")
        args = dict(chat=chat, messages=[m], result="answered", text="확인 중")
        for more, words in (
                (dict(task=task, contract=dict(v=1, responsibility="none")), ["task 있음", 'responsibility="none"', "contract.turn 없음"]),
                (dict(task=task, contract=dict(v=1, responsibility="held")), ["contract.turn 없음", "get_record"]),
                (dict(contract=dict(v=1, responsibility="held", turn=1)), ["task 없음", "contract.turn 있음"]),
                (dict(contract=dict(v=1, responsibility="take")), ['result="answered"', 'responsibility="take"']),
                (dict(contract=dict(v=1, responsibility="resume")), ["review_action"]),
                (dict(contract=dict(v=1, responsibility="none"), next_action="다음"), ["add_note"])):
            with self.subTest(words=words):
                self.has(words, self.says("reply", **args | more))
        self.assertIn("지금은 1번째", self.says("reply", **args, task=task, contract=dict(v=1, responsibility="held", turn=9)))
        self.call("reply", **args, task=task, contract=dict(v=1, responsibility="held", turn=1))

    # my own work, described back to me

    def test_a_retry_that_differs_names_the_fields(self):
        task, m = self.planned()
        text = self.says("create_task", **self.register(m, goal="다른 목적", contract=PLAN | {"scope": "external"}))
        self.has([task, "contract, goal", "get_record"], text)
        self.assertNotIn("다른 목적", text)
        self.assertFalse(self.call("create_task", **self.register(m, contract=PLAN))["created"])

    def test_the_same_title_for_other_words_is_not_told_to_be_dropped(self):
        task, m = self.planned()
        _, other = self.say("같은 이름으로 따로 하나 더 부탁해")
        text = self.says("create_task", **self.register(other, contract=PLAN))  # refused as before
        self.has([task, "user_messages", "같은 일이면", "새 일이면 버리지 말고", "title과 goal"], text)
        self.assertNotIn("새로 만들지 말고", text)
        self.assertTrue(self.call("create_task", **self.register(other, title="합성 둘째 일", goal="g2", contract=PLAN))["created"])

    def test_a_result_that_does_not_fit_the_plan(self):
        task, m = self.planned()
        self.call("reply", chat="H-1", messages=[m], result="answered", text="맡아 둠", task=task, contract=dict(v=1, responsibility="held", turn=1))
        fit = dict(v=1, scope="delivery", outside="none", status="completed", pending=[], follow_up="none", sources=[m])
        args = dict(task=task, turn=1, outcome="completed", summary="s", evidence=["e"])
        for change, words in ((dict(scope="external"), ['scope="delivery"', "work_contract.plan"]),
                              (dict(sources=[m + 100]), ["work_contract.sources", f"[{m}]"]),
                              (dict(status="incomplete"), ["outcome", "not_completed"]),
                              (dict(pending=["남음"]), ["pending=[]"]),
                              (dict(follow_turn=1), ["follow_turn"]),
                              (dict(consent=1), ["report_only=true"])):
            with self.subTest(change=change):
                self.has(words, self.says("done", **args, contract=fit | change))
        self.call("done", **args, contract=fit)

    def test_a_task_not_ready_to_answer_from(self):
        task, _ = self.planned()
        chat, m = self.say("상황 알려 줘")
        args = dict(chat=chat, messages=[m], result="answered", text="확인 중", task=task, contract=dict(v=1, responsibility="held", turn=1))
        self.now += 7200
        self.has([task, "next_check", "add_note"], self.says("reply", **args))

    def held(self, task, chat, message, turn=1, me="elm"):
        return dict(me=me, chat=chat, messages=[message], result="answered", text="확인 중", task=task, contract=dict(v=1, responsibility="held", turn=turn))

    def test_holding_the_turn_of_anothers_work_is_not_holding_that_work(self):
        task = self.s.create_task("lark", "검토 받을 일", "g", "d", "elm", review=True)["task"]["id"]
        self.s.done("elm", task, 1, "completed", "요약")  # now lark's turn, to review elm's work
        self.s.ack("lark", task, 2, datetime.fromtimestamp(self.now + 3600, timezone.utc), "검수")
        # Over the tools the work stays in elm's conversation, which refuses it too. So the gate is asked with that very conversation:
        # only whose work it is stands in the way.
        def work(db, now):
            self.c._place(db, self.s._row(db, "tasks", task, "T"))
            return self.c._held_task(db, now, "lark", self.s._row(db, "tasks", task, "T")["chat"], task, 2)

        with self.assertRaisesRegex(Refused, "지금 이 대화에서 맡고 있는 작업"):
            self.s._run(work)

    def test_work_not_yet_received_is_not_held(self):
        task = self.s.create_task("lark", "아직 안 받은 일", "g", "d", "elm")["task"]["id"]
        chat, m = self.say("상황 알려 줘")
        self.has([task, "ack"], self.says("reply", **self.held(task, chat, m)))

    def test_work_of_another_conversation_is_not_held_from_this_one(self):
        task, _ = self.planned()
        branch = self.branch()
        _, m = self.say("여기서도 알려 줘", chat=branch)
        self.has([task, "H-1", "get_record"], self.says("reply", **self.held(task, branch, m)))

    def test_review_terms_and_notices(self):
        task, m = self.planned()
        base = dict(task=task, turn=1, term="hold", source_message=m, quote=ASK, quote_start=0, quote_end=len(ASK))
        self.has(["aside_action", 'term="aside"'], self.says("record_review_term", **base, aside_action="x"))
        self.has(["term은", "scope는"], self.says_direct(**base | {"term": "bogus"}))
        notice = dict(kind="notice", about="a", text="합성 소식")
        self.has(["contract.turn", "held"], self.says("contact_user", **notice, ref=task, contract=dict(v=1, responsibility="held")))
        self.has(["ref를 적지"], self.says("contact_user", **notice, ref=task, contract=dict(v=1, responsibility="deliver")))

    def says_direct(self, **args):
        with self.assertRaises(Refused) as caught:
            self.c.record_review_term("elm", args.pop("task"), args.pop("turn"), args.pop("term"), args.pop("source_message"), **args)
        return str(caught.exception)

    def test_shape_errors_name_public_fields_only(self):
        with self.assertRaises(Refused) as caught:
            ct.parse(ct.Reply, dict(v=1, responsibility="bogus-value", secret_name=1, plan=dict(v=1, scope="delivery")))
        text = str(caught.exception)
        self.has(["contract.responsibility (허용 값:", "contract.plan.outside (필수)", "지원하지 않는 필드"], text)
        for hidden in ("secret_name", "bogus-value"):
            self.assertNotIn(hidden, text)

    # nothing about what is not the caller's

    def test_another_assistants_work_stays_plain(self):
        task, _ = self.planned()
        chat, m = self.say("lark에게 한 말", who="lark")
        for turn in (1, 9):
            args = dict(me="lark", chat=chat, messages=[m], result="answered", text="네", task=task,
                        contract=dict(v=1, responsibility="held", turn=turn))
            text = self.says("reply", **args)
            for hidden in ("H-1", ASK, "합성 일", "next_check", "add_note"):
                self.assertNotIn(hidden, text)
        notice = dict(me="lark", kind="notice", about="a", text="t", ref=task, contract=dict(v=1, responsibility="none"))
        self.assertEqual(self.says("contact_user", **notice), PLAIN)

    def test_no_access_says_no_more_than_before(self):
        branch = self.branch()
        naming = dict(v=1, source="assistant")
        self.assertEqual(self.says("change_chat", me="lark", chat=branch, title="x", contract=naming), "이 대화는 elm의 대화입니다.")
        # What only rests on the call itself is said before any record is read, the same for one that exists and one that does not.
        self.assertEqual(self.says("change_chat", me="nobody", chat=branch, contract=naming),
                         self.says("change_chat", me="nobody", chat="H-999", contract=naming))


class Bare(unittest.TestCase):
    """A `require` without words falls back to one sentence for everything. These are meant to: each asks whether something is the
    caller's to touch, or whether the records hold together. A new one has to be put here on purpose."""

    def test_only_these_say_nothing(self):
        found = []
        for name in ("chat.py", "contracts.py"):
            source = (Path(__file__).parent / name).read_text()
            for node in ast.walk(ast.parse(source)):
                if (isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(node.func, "id", "")) == "require"
                        and len(node.args) == 1 and not node.keywords):
                    found.append(ast.get_source_segment(source, node.args[0]).split("\n")[0])
        self.assertEqual(sorted(found), [
            "me != USER",  # the screen's own calls
            "not aim or me != USER",
            'not origin or self._placed(db, t)["chat"] == t["chat"]',  # the records of a placement
            'place["who"] == me',  # whose conversation
            't["worker"] == me',  # whose work
        ])


if __name__ == "__main__":
    unittest.main()
