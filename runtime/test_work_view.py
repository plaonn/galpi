"""inbox(view='work') (work_view.py). Made-up conversations only."""

import asyncio
from contextlib import closing
import json
import sqlite3
import unittest
from unittest.mock import AsyncMock, patch

from mcp.server.fastmcp import FastMCP

from store import USER
from test_chat import ended_as_before
from test_inbox_order import Tool
from test_steps import ADD
from test_store import HOUR
from work_view import fingerprint


class ViewCase(Tool):
    def work(self, title="숙소 예약", chat=None, who="elm"):
        """As in StepCase, with the next check counted from now."""
        chat = chat or self.branch
        _, m = self.say(f"{title} 해 줘", who, chat)
        check = self.at((self.now - self.at(0).timestamp()) / HOUR + 48)
        return self.c.reply(who, chat, [m], "맡을게요.", "taking", title, "끝냄", check)["task"]["id"]

    def view(self, who="elm", **more):
        return self.c.work_view(who, **more)

    def items(self, lane=None, who="elm"):
        return [i for i in self.view(who, limit=200)["items"] if lane in (None, i["lane"])]

    def refs(self, lane=None):
        return [i["ref"] for i in self.items(lane)]

    def acts(self, lane="do"):
        return [(i["ref"], i["act"]) for i in self.items(lane)]

    def tool(self, **more):
        return self.inbox(**more)

    def dump(self):
        with closing(self.s._connect()) as db:
            return list(db.iterdump())

    def arranged(self):
        a, b = self.branch, self.under(self.base, "나")
        kid = self.under(a, "자식")
        return a, b, kid


class Order(ViewCase):
    def test_replies_lead_do_and_only_the_branch_order_counts_among_them(self):
        a, b, kid = self.arranged()
        task = self.work("일", chat=kid)
        self.now += 72 * HOUR  # the task is late, and replies still come before it
        for chat in (self.base, b, a, kid):
            self.say("새 말", chat=chat)
            self.now += 1
        self.assertEqual(self.acts(), [(kid, "reply"), (a, "reply"), (b, "reply"), (self.base, "reply"), (task, "check")])
        self.now += 2 * HOUR
        self.say("더", chat=a)
        self.top(b, self.base)
        self.assertEqual(self.refs("do")[:4], [b, kid, a, self.base])

    def test_late_work_goes_first_and_an_earlier_placed_step_before_both(self):
        a, b, kid = self.arranged()
        old = self.work("늦어질 일", chat=b)
        self.now += 72 * HOUR
        fresh = self.work("새 일", chat=kid)
        self.assertEqual(self.acts(), [(old, "check"), (fresh, "continue")])
        steps = self.change(ADD("먼저"), ADD("나중"), chat=b)["steps"]
        first, second = (s["step"] for s in steps[-2:])
        blocker = self.work("앞 일", chat=b)
        self.change({"do": "own", "step": first, "task": blocker}, {"do": "own", "step": second, "task": old}, chat=b)
        self.assertEqual([i for i in self.refs("do") if i.startswith("T-")], [fresh, blocker])
        self.assertEqual([(i["ref"], i["on"], i["by"]) for i in self.items("wait")], [(old, "step", [first])])

    def test_an_open_child_is_a_dependency_and_the_place_the_program_gave_is_none(self):
        out = self.change(ADD("1단계"), ADD("2단계"))
        parent = self.work("큰 일")
        self.assertIn((parent, "continue"), self.acts())
        step = [i for i in self.items("do") if i["act"] == "step"]
        self.assertEqual([(i["ref"], i["turn"], i["steps"]) for i in step], [(self.branch, self.version(), [out["steps"][0]["step"]])])
        child = self.s.create_task("elm", "하위", "g", "d", "spruce", parent=parent)["task"]["id"]
        self.assertEqual({i["ref"]: (i.get("on"), i.get("by")) for i in self.items("wait")},
                         {parent: ("subtask", [child]), child: ("assistant", ["spruce"])})

    def test_a_question_or_decision_is_shown_and_holds_nothing_back(self):
        a, b = self.work("결정 붙은 일"), self.work("물음 붙은 일")
        self.c.propose("elm", a, "어느 안?", ["가", "나"], "가", "합성")
        self.c.contact("elm", "question", "확인", "이대로 둘까요?", ref=b)
        rows = self.items("do")
        self.assertEqual([(i["ref"], i["act"], [x[0] for x in i["asks"]]) for i in rows], [(a, "continue", ["D"]), (b, "continue", ["C"])])
        self.assertEqual(self.items("wait"), [])


class Acts(ViewCase):
    def test_reviews_requests_and_what_is_stuck(self):
        made = self.s.create_task("elm", "맡긴 일", "g", "d", "spruce", True)["task"]["id"]
        self.s.done("spruce", made, 1, "completed", "끝", ["근거"])
        self.assertEqual(self.acts(), [(made, "receive")])
        self.s.ack("elm", made, 2, self.at(48))
        self.assertEqual(self.acts(), [(made, "review")])
        handed = self.s.create_task("elm", "또 맡긴 일", "g", "d", "spruce")["task"]["id"]
        self.assertEqual(self.acts("wait"), [(handed, "look")])
        self.now += 25 * HOUR
        self.assertIn((handed, "unstick"), self.acts())
        self.assertEqual(self.acts("wait"), [])

    def test_the_users_turn_waits_and_a_talked_over_review_is_asked_again(self):
        _, message = self.say("초안 써 줘", chat=self.branch)
        task = self.c.reply("elm", self.branch, [message], "맡을게요.", "taking", "초안", "끝냄", self.at(48))["task"]["id"]
        self.s.done("elm", task, 1, "completed", "초안", ["파일"], ["표"], "표가 맞으면")
        self.assertEqual(([(i["ref"], i["on"]) for i in self.items("wait")], self.items("do")), ([(task, "user")], []))
        _, talk = self.say("이 부분은 왜 이래?", chat=self.branch)
        self.c.reply("elm", self.branch, [talk], "이래서요.", "answered")
        self.assertEqual(self.items("do"), [])  # a question leaves the card: nothing is asked again
        ended_as_before(self.c, task, talk)
        self.assertEqual(self.acts(), [(task, "ask_again")])

    def test_tracking_and_watches_wait_until_their_time_and_are_then_looked_at(self):
        task = self.work("지켜보기")
        self.c.track(task, 1, True, "elm")
        self.s.start_watch("elm", "추적", "대상", "조건", 60, self.at(100))
        self.assertEqual(self.items("do"), [])
        self.assertEqual([(i["ref"], i["on"]) for i in self.items("wait")], [(task, "time"), ("W-1", "time")])
        self.assertEqual(self.view()["wake"], self.items("wait")[1]["wake"])  # the watch is due before the task's check
        self.now += 90 * 60
        self.assertEqual([(i["ref"], i["act"], i["why"]) for i in self.items("do")], [("W-1", "look", "due")])
        self.now += 72 * HOUR
        self.assertEqual(self.acts(), [(task, "look"), ("W-1", "look")])


class Audit(ViewCase):
    def test_a_question_another_assistant_asked_about_the_task_is_not_given(self):
        task = self.s.create_task("elm", "맡긴 일", "g", "d", "spruce")["task"]["id"]
        self.s.ack("spruce", task, 1, self.at(48))
        theirs = self.c.contact("spruce", "question", "확인", "이대로 둘까요?", ref=task)["contact"]
        self.assertNotIn(theirs, json.dumps(self.view()))
        self.assertEqual(next(i for i in self.items(who="spruce") if i["ref"] == task)["asks"], [theirs])

    def test_a_row_that_became_due_without_moving_starts_over(self):
        self.s.start_watch("elm", "추적", "대상", "조건", 60, self.at(100))
        self.c.contact("elm", "question", "확인", "이대로 둘까요?")
        first = self.view(limit=1)
        self.assertEqual([(i["ref"], i["lane"]) for i in first["items"]], [("W-1", "wait")])
        self.now += 90 * 60
        again = self.view(after=first["next"], limit=1)
        self.assertEqual((again.get("restarted"), [(i["ref"], i["lane"]) for i in again["items"]]), (True, [("W-1", "do"), ("C-1", "wait")]))

    def test_the_view_does_not_wake_the_delivery_loop(self):
        def rings(arguments):
            self.hooks.bell.clear()
            with patch.object(FastMCP, "call_tool", AsyncMock(return_value=[])):
                asyncio.run(self.server.call_tool("inbox", arguments))
            return self.hooks.bell.is_set()

        self.assertEqual((rings({"view": "work"}), rings({"view": "full"}), rings({})), (False, True, True))


class Shape(ViewCase):
    def test_title_and_next_are_cut_and_nothing_said_is_given(self):
        chat = self.open("비밀 대화 이름")
        task = self.work("가" * 90, chat=chat)
        self.s.note("elm", task, "비밀 기록", next_action="나 " * 90)
        self.say("비밀 말", chat=chat)
        out = self.view()
        row = out["items"][1]
        self.assertEqual((len(row["title"]), len(row["next"]), row["title"][-1], row["chat"], row["turn"]), (60, 80, "…", chat, 1))
        self.assertNotIn("비밀", json.dumps(out, ensure_ascii=False))

    def test_lanes_hold_everything_once_and_nothing_is_offered_to_close(self):
        a, b, kid = self.arranged()
        empty = self.under(self.base, "빈 갈래")
        mine = self.work("할 일", chat=a)
        unreceived = self.s.create_task("spruce", "받지 않은 일", "g", "d", "elm")["task"]["id"]
        handed = self.s.create_task("elm", "맡긴 일", "g", "d", "spruce")["task"]["id"]
        done = self.s.create_task("elm", "끝난 일", "g", "d", "spruce")["task"]["id"]
        self.s.done("spruce", done, 1, "completed", "끝")
        self.assertEqual({lane: self.refs(lane) for lane in ("do", "wait", "info")}, {"do": [mine, unreceived], "wait": [handed], "info": [done]})
        out = self.view(limit=1)
        self.assertEqual((out["counts"], out["total"], out["remaining"]), ({"do": 2, "wait": 1, "info": 1}, 4, 3))
        self.assertTrue(self.items("info")[0]["new"])
        self.assertNotIn(empty, json.dumps(self.view()))

    def test_the_oldest_active_row_is_named_on_every_page(self):
        first = self.work("가장 오래된 일", chat=self.base)
        self.now += 60
        self.work("새 일")
        page = self.view(limit=1)
        self.assertNotEqual(page["items"][0]["ref"], first)
        self.assertEqual(page["oldest"]["ref"], first)

    def test_another_assistant_sees_only_its_own_and_no_chat_of_the_other_side(self):
        theirs = self.open("남의 갈래", "spruce")
        self.say("남의 말", "spruce", theirs)
        other = self.work("남의 일", chat=theirs, who="spruce")
        task = self.work("내 일")
        self.assertEqual(self.refs(), [task])
        self.assertEqual([i["ref"] for i in self.items(who="spruce")], [theirs, other])
        handed = self.s.create_task("elm", "맡긴 일", "g", "d", "spruce")["task"]["id"]
        self.s._run(lambda db, now: db.execute("UPDATE tasks SET chat=? WHERE id=?", (int(theirs[2:]), int(handed[2:]))))
        row = next(i for i in self.items("wait") if i["ref"] == handed)
        self.assertNotIn("chat", row)


class Pages(ViewCase):
    def many(self, n):
        return [self.work(f"일 {i}") for i in range(n)]

    def walk(self, limit):
        seen, after = [], ""
        while True:
            out = self.view(after=after, limit=limit)
            self.assertNotIn("restarted", out)
            self.assertEqual(out["remaining"], out["total"] - len(seen) - len(out["items"]))
            seen += [i["ref"] for i in out["items"]]
            if not (after := out["next"]):
                return seen

    def test_fifteen_at_a_time_and_no_more_than_two_hundred(self):
        tasks = self.many(33)
        out = self.view()
        self.assertEqual(([i["ref"] for i in out["items"]], out["total"]), (tasks[:15], 33))
        self.assertEqual(self.walk(15), tasks)
        self.assertEqual(self.walk(1), tasks)
        self.assertEqual(len(self.view(limit=10 ** 6)["items"]), 33)

    def test_a_row_inserted_removed_or_moved_among_the_read_ones_starts_over(self):
        tasks = self.many(6)
        first = self.view(limit=3)
        self.say("새 말")  # inserted ahead
        again = self.view(after=first["next"], limit=3)
        self.assertEqual((again["restarted"], [i["ref"] for i in again["items"]]), (True, [self.base, *tasks]))  # a larger page then
        first = self.view(limit=4)
        self.s.done("elm", tasks[0], 1, "completed", "끝")  # removed
        self.assertTrue(self.view(after=first["next"], limit=4)["restarted"])
        first = self.view(limit=3)
        self.say("또", chat=self.base)  # its turn changed
        self.assertTrue(self.view(after=first["next"], limit=3)["restarted"])

    def test_what_changes_no_row_or_order_goes_on(self):
        tasks = self.many(4)
        first = self.view(limit=2)
        self.s.note("elm", tasks[0], "기록", next_action="다음")  # a field, not the row
        extra = self.work("뒤에 온 일")
        out = self.view(after=first["next"], limit=10)
        self.assertNotIn("restarted", out)
        self.assertEqual([i["ref"] for i in out["items"]], [*tasks[2:], extra])

    def test_a_cursor_made_up_or_broken_reads_from_the_head(self):
        self.many(3)
        real = self.view(limit=2)["next"]
        for cursor in ("x", "0:" + fingerprint([]), "99:" + real[2:], real + "0", "²:" + real[2:], "-1:" + real[2:],
                       "9" * 40 + ":" + real[2:], "2:" + "g" * 32, "2:'; DROP TABLE tasks;--", ":"):
            out = self.view(after=cursor, limit=1)
            self.assertEqual((out["restarted"], len(out["items"])), (True, 3), cursor)


class ReadOnly(ViewCase):
    def test_reading_writes_nothing_even_with_a_watch_past_its_end(self):
        key = self.hooks.link("elm").rsplit("/", 1)[1]
        self.work("일")
        self.say("안 읽은 말")
        self.s.create_task("spruce", "받지 않은 일", "g", "d", "elm")
        done = self.s.create_task("elm", "끝난 일", "g", "d", "spruce")["task"]["id"]
        self.s.done("spruce", done, 1, "completed", "끝")
        self.s.start_watch("elm", "추적", "대상", "조건", 60, self.at(1))
        number = self.hooks.number(key)
        self.now += 5 * HOUR  # expired: any other reading would settle it here
        before = self.dump()
        first = self.view(limit=1)
        self.view(after=first["next"])
        self.inbox(view="work")
        self.assertEqual(self.dump(), before)
        self.assertEqual([(i["ref"], i["why"]) for i in self.items("do") if i["ref"].startswith("W-")], [("W-1", "expired")])
        self.assertEqual(self.dump(), before)
        self.inbox()  # the full inbox does what it always did
        self.assertNotEqual(self.dump(), before)
        self.assertEqual(self.hooks.number(key) >= number, True)
        self.assertEqual(self.items("info")[0].get("new"), None)

    def test_the_tool_default_is_the_inbox_as_it_was(self):
        self.work("일")
        old = self.inbox()
        self.assertEqual(old, self.inbox(view="full", after="1:x", limit=1))
        self.assertEqual(list(old), ["me", "now", "to_receive", "holding", "stalled_requests", "recent_results",
                                     "watches_i_run", "my_open_questions", "chats", "tool_contract"])
        short_view = self.inbox(view="work")
        self.assertEqual((short_view["view"], short_view["tool_contract"]), ("work", old["tool_contract"]))


if __name__ == "__main__":
    unittest.main()
