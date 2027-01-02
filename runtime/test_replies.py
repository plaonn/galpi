from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import sqlite3
from unittest.mock import patch

from chat import Chats
from test_chat import ChatCase
from store import Refused


class Replies(ChatCase):
    def msg(self, text, parent=None):
        self.c.say("H-1", text, reply_to=parent)
        return self.c.read("H-1")["waiting"][-1]["id"]

    def answer(self, ids, text):
        self.c.reply("elm", "H-1", ids, text, "answered")
        return self.c.read("H-1")["recent"][-1]["id"]

    def test_exact_edges_and_branch_only(self):
        a = self.msg("A")
        b = self.answer([a], "B")
        c = self.msg("C", b)
        self.msg("sibling", b)
        self.answer([c], "descendant")
        child = self.c.open("elm", "갈래", message=c)["id"]
        out = self.c.read(child, me="elm")
        self.assertEqual([x["id"] for x in out["started_from"]["ancestors"]], [b, a])
        self.assertNotIn("sibling", str(out))
        self.assertNotIn("descendant", str(out))
        self.refused("내 대화가 아닙니다", self.c.read, child, me="lark")
        other = self.c.open("elm", "이동")["id"]
        self.c.move(child, other, "H-1", 0)
        moved = self.c.read(child, me="elm")
        self.assertEqual(moved["moved"]["first_started_from"], {"chat": "H-1", "message": c})
        self.assertNotIn("ancestors", moved["started_from"])
        self.assertEqual(self.c.show(child)["first"]["ancestors"], out["started_from"]["ancestors"])
        self.c.move_back(child, 1)
        self.assertEqual(self.c.read(child)["started_from"], out["started_from"])

    def test_multi_parent_order_and_limits(self):
        users = [self.msg(str(n) * 450) for n in range(7)]
        result = self.answer(users[::-1], "모두 답함")
        self.assertEqual(self.c.read("H-1")["recent"][-1]["reply_to"], users[::-1])
        child = self.c.open("elm", "갈래", message=result)["id"]
        start = self.c.read(child)["started_from"]
        self.assertEqual(start["reply_to"], users[::-1])
        self.assertEqual([p["id"] for p in start["ancestors"]], users[::-1][:5])
        self.assertEqual(sum(len(p["text"]) for p in start["ancestors"]), 1500)
        self.assertTrue(all(p["cut"] for p in start["ancestors"]))

    def test_recent_once_long_chain_and_separate_task(self):
        ids = [self.msg("첫말")]
        for n in range(7):
            ids.append(self.msg(f"말{n}", ids[-1]))
        last = self.c.read("H-1")["waiting"][-1]
        self.assertEqual(last["reply_to"], ids[-2:-3:-1])
        self.assertNotIn("task", last)
        self.assertNotIn("asks_about", last)
        self.assertEqual([x["id"] for x in last["ancestors"]], ids[-2:-7:-1])
        self.assertTrue(all("text" not in x for x in last["ancestors"]))
        self.answer([ids[0]], "답")
        for n in range(12):
            self.answer([self.msg(f"메시지{n}")], "답")
        self.assertEqual(self.c.read("H-1")["waiting"][0]["ancestors"][0]["text"], "첫말")

    def test_system_future_other_chat_invalid_types_and_auto(self):
        a = self.msg("하나")
        other = self.c.start("elm", "말", title="아래", parent="H-1")["id"]
        system = self.c.show("H-1")["messages"][-1]["id"]
        foreign = self.c.show(other)["messages"][-1]["id"]
        _, lark = self.say("별개", "lark")
        task = self.c.give("elm", "중단")["task"]
        self.c.act(task, 1, "stop")
        auto = self.c.show("H-1")["messages"][-1]
        self.assertTrue(auto["auto"])
        for ident in (system, foreign, lark, 123456, "1", 0, -1, True, 1 << 70, auto["id"]):
            before = self.rows()
            with self.assertRaises(Refused):
                self.c.say("H-1", "보내지 않음", reply_to=ident)
            self.assertEqual(before, self.rows())
        self.assertNotIn("reply_to", self.c.read("H-1")["waiting"][0])
        self.assertEqual(a, 1)

    def test_no_retroactive_edges_and_sql_guards(self):
        a, b = self.msg("하나"), self.msg("둘")
        self.assertNotIn("reply_to", self.c.show("H-1")["messages"][-1])
        c = self.msg("셋", a)
        self.c.start("lark", "다른 대화")
        with closing(self.s._connect()) as db:
            for msg, parent, who in [(a, b, "elm"), (b, b, "elm"), (b, a, "lark"), (c+1, c, "lark")]:
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute("INSERT INTO reply_edges VALUES(?,?,0,?)", (msg, parent, who))
            for sql in ("DELETE FROM reply_edges", "UPDATE reply_edges SET parent=2"):
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute(sql)

    def test_atomic_and_race(self):
        a = self.msg("질문")
        before = self.rows()
        with patch.object(self.c, "_replies", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            self.answer([a], "답")
        self.assertEqual(before, self.rows())
        def attempt(text):
            try:
                return self.answer([a], text)
            except Refused:
                return None
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(bool(x) for x in pool.map(attempt, ["답1", "답2"])), 1)
        self.assertEqual(self.c.show("H-1")["messages"][-1]["reply_to"], [a])

    def test_report_and_review(self):
        a = self.msg("설계 설명")
        t = self.c.reply("elm", "H-1", [a], "네", "taking", "설계 설명", "설명", self.at(1), report_only=True)["task"]["id"]
        self.assertEqual(self.c.show("H-1")["messages"][-1]["reply_to"], [a])
        self.handed_in("elm", t, 1, "completed", "결과", ["표"])  # a card, as a success was handed in before
        self.c.say("H-1", "다시", t, reply_to=a)
        m = self.c.read("H-1")["waiting"][0]["id"]
        self.c.reply("elm", "H-1", [m], "네", "answered", task=t, review_action="revise", review_turn=2, next_action="검토", next_check=self.at(1))
        self.assertEqual(self.c.show("H-1")["messages"][-1]["reply_to"], [m])
        self.assertEqual(self.c.task(t)["turn"], 3)

    def test_old_db_without_reply_edges_upgrades_without_reconstruction(self):
        a = self.msg("이전 질문")
        b = self.answer([a], "이전 답변")
        with closing(self.s._connect()) as db:
            db.execute("DROP TABLE reply_edges")
            db.commit()
        upgraded = Chats(self.s)
        shown = upgraded.show("H-1")["messages"]
        self.assertNotIn("reply_to", shown[-1])
        self.assertNotIn("previews", shown[-1])
        upgraded.say("H-1", "새 답장", reply_to=b)
        last = upgraded.read("H-1")["waiting"][-1]
        self.assertEqual(last["reply_to"], [b])
        self.assertEqual([x["id"] for x in last["ancestors"]], [b])
