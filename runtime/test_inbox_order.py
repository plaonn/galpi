"""The default inbox keeps its order and fields. Made-up conversations only."""

import asyncio
from types import SimpleNamespace
import unittest

from hooks import Hooks
from server import build
from test_steps import ADD, StepCase
from test_store import HOUR


class QueueCase(StepCase):
    def setUp(self):
        super().setUp()
        self.base = self.home["elm"]

    def under(self, parent, title):
        """A branch below another, as the user arranges them."""
        ident = self.open(title)
        if parent != self.base:
            self.c.move(ident, parent, self.base, 0, me="elm")
        return ident

    def top(self, chat, parent):
        self.c.reorder(chat, parent, self.c.state()["sibling_order"][parent]["seen"], "top")

class Tool(QueueCase):
    def setUp(self):
        super().setUp()
        self.hooks = Hooks(self.s, "https://h.example", lambda *a: None)
        self.server = build(self.s, self.hooks, self.c)
        inbox = self.server._tool_manager.get_tool("inbox").fn
        ctx = SimpleNamespace(request_context=SimpleNamespace(request=SimpleNamespace(scope={"assistant": "elm"})))
        self.inbox = lambda **given: asyncio.run(inbox(ctx, **given))

    def test_the_inbox_keeps_its_fields_and_needs_no_argument(self):
        self.work("일")
        old = self.inbox()
        self.assertEqual({k: v for k, v in old.items() if k != "tool_contract"}, self.s.inbox("elm") | {"chats": self.c.waiting("elm")})
        self.assertEqual(list(old), ["me", "now", "to_receive", "holding", "stalled_requests", "recent_results",
                                     "watches_i_run", "my_open_questions", "chats", "tool_contract"])
        schema = next(t for t in asyncio.run(self.server.list_tools()) if t.name == "inbox").inputSchema
        self.assertEqual(schema.get("required", []), [])
        self.assertEqual({k: v["default"] for k, v in schema["properties"].items()}, {"view": "full", "after": "", "limit": 15})


class DefaultOrder(Tool):
    """The order is the one the inbox always had: how the branches hang and are arranged changes nothing."""

    def arranged(self):
        a, b = self.branch, self.under(self.base, "나")
        kid = self.under(a, "자식")
        self.top(b, self.base)
        return a, b, kid

    def test_turns_are_listed_as_they_came(self):
        a, b, kid = self.arranged()
        made = []
        for chat in (self.base, a, b, kid):
            made.append(self.work(f"일 {chat}", chat=chat))
            self.now += 60
        sent = []
        for title in ("첫째", "둘째"):
            sent.append(self.s.create_task("spruce", title, "g", "d", "elm")["task"]["id"])
            self.now += 60
        out = self.inbox()
        self.assertEqual([t["id"] for t in out["holding"]], made)
        self.assertEqual([t["id"] for t in out["to_receive"]], sent)
        self.now += 72 * HOUR  # late work stays where it was
        self.assertEqual([t["id"] for t in self.inbox()["holding"]], made)

    def test_waiting_conversations_oldest_words_first(self):
        a, b, kid = self.arranged()
        for chat in (self.base, b, a, kid):
            self.say("새 말", chat=chat)
            self.now += 1
        order = lambda: [c["chat"] for c in self.inbox()["chats"]]
        self.assertEqual(order(), [self.base, b, a, kid])
        self.now += 2 * HOUR
        self.assertEqual(order(), [self.base, b, a, kid])


if __name__ == "__main__":
    unittest.main()
