"""The order of an assistant's work (branches.py). Made-up conversations only."""

import asyncio
from contextlib import closing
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

    def test_the_inbox_keeps_its_fields_and_takes_no_argument(self):
        self.work("일")
        old = self.inbox()
        self.assertEqual({k: v for k, v in old.items() if k != "tool_contract"}, self.s.inbox("elm") | {"chats": self.c.waiting("elm")})
        self.assertEqual(list(old), ["me", "now", "to_receive", "holding", "stalled_requests", "recent_results",
                                     "watches_i_run", "my_open_questions", "chats", "tool_contract"])
        schema = next(t for t in asyncio.run(self.server.list_tools()) if t.name == "inbox").inputSchema
        self.assertEqual(schema.get("properties", {}), {})


class FullInboxOrder(Tool):
    """The inbox says what it said before; only the order of my turns and waiting conversations follows the branches."""

    def dump(self):
        with closing(self.s._connect()) as db:
            return list(db.iterdump())

    def ids(self, key="holding"):
        return [t["id"] for t in self.inbox()[key]]

    def same_entries(self):
        full, stored = self.inbox(), self.s.inbox("elm")
        by_id = lambda entries: sorted(entries, key=lambda e: e["id"])
        for key, value in stored.items():
            self.assertEqual(by_id(full[key]) if key in ("to_receive", "holding") else full[key],
                             by_id(value) if key in ("to_receive", "holding") else value, key)

    def test_leaves_first_then_siblings_as_arranged_then_work_without_a_branch(self):
        a, b = self.branch, self.under(self.base, "나")
        kid = self.under(a, "자식")
        loose = self.s.create_task("elm", "갈래 없는 일", "g", "d", "elm")["task"]["id"]
        self.s.ack("elm", loose, 1, self.at(48))
        in_base, in_a, in_b, in_kid = (self.work(f"일 {c}", chat=c) for c in (self.base, a, b, kid))
        self.assertEqual(self.ids(), [in_kid, in_a, in_b, in_base, loose])
        self.top(b, self.base)
        self.assertEqual(self.ids(), [in_b, in_kid, in_a, in_base, loose])
        self.same_entries()

    def test_late_work_comes_first_oldest_first(self):
        kid = self.under(self.branch, "자식")
        older, newer = self.work("부모 일"), None
        self.now += HOUR
        newer = self.work("둘째", chat=self.under(self.base, "둘째"))
        self.now += HOUR
        fresh = self.work("자식 일", chat=kid)
        self.assertEqual(self.ids(), [fresh, older, newer])
        self.s.note("elm", fresh, "미룸", next_check=self.at(200))
        self.now += 72 * HOUR
        self.assertEqual(self.ids(), [older, newer, fresh])

    def test_nothing_comes_before_what_it_waits_for(self):
        other = self.under(self.base, "다른 갈래")
        parent = self.work("큰 일")
        child = self.work("하위 일", chat=other)
        self.s._run(lambda db, now: db.execute("UPDATE tasks SET parent=? WHERE id=?", (int(parent[2:]), int(child[2:]))))
        self.assertEqual(self.ids(), [child, parent])
        steps = self.change(ADD("먼저"), ADD("나중"), chat=other)["steps"]
        first, second = (s["step"] for s in steps[-2:])
        blocker = self.work("앞 일", chat=other)
        self.change({"do": "own", "step": second, "task": child}, {"do": "own", "step": first, "task": blocker}, chat=other)
        self.assertEqual(self.ids(), [blocker, child, parent])
        self.now += 72 * HOUR  # late, and still not ahead of what it waits for
        self.assertEqual(self.ids(), [blocker, child, parent])

    def test_waiting_conversations_late_first_then_by_branch(self):
        a, b = self.branch, self.under(self.base, "나")
        kid = self.under(a, "자식")
        for chat in (self.base, b, a, kid):
            self.say("새 말", chat=chat)
            self.now += 1
        order = lambda: [c["chat"] for c in self.inbox()["chats"]]
        self.assertEqual(order(), [kid, a, b, self.base])
        late = self.under(self.base, "늦은 말")
        self.now += 2 * HOUR
        self.say("방금", chat=late)
        self.assertEqual(order(), [self.base, b, a, kid, late])  # all four silent for too long: oldest first, as before

    def test_ordering_marks_nothing_read_or_seen(self):
        key = self.hooks.link("elm").rsplit("/", 1)[1]
        self.work("일")
        self.say("안 읽은 말")
        before = self.c.show(self.branch), self.dump()
        self.c.prioritized("elm", self.s.inbox("elm"))
        self.c.waiting("elm")
        self.assertEqual((self.c.show(self.branch), self.dump()), before)
        number = self.hooks.number(key)
        self.inbox()
        with closing(self.s._connect()) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM reads WHERE who='elm' AND upto>=(SELECT MAX(id) FROM messages)").fetchone()[0], 0)
        self.assertEqual(self.hooks.number(key), number)


if __name__ == "__main__":
    unittest.main()
