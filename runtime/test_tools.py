"""What each tool says about itself has to be what it does."""

import asyncio
import hashlib
from contextlib import closing
import inspect
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
import unittest

from chat import Chats
from hooks import Hooks
from looks import Looks
from server import LookChange, StepChange, build
from store import Refused, Store

NOW = 1_800_000_000
READ = {"get_record", "search", "my_chats", "my_warnings", "read_context", "look_back", "read_looks", "read_steps", "list_attachments", "read_attachment", "succeed"}
DESTROY = {"abort_upload", "reply", "done", "record_answer", "save_memo", "new_work_link", "end_watch", "withdraw_decision", "withdraw_request", "settle_warning", "record_standing", "propose_looks"}
ONCE = READ | {"append_upload", "finish_upload", "abort_upload", "inbox", "read_chat", "reply", "ack", "reassign", "done", "save_memo", "end_watch", "withdraw_decision", "withdraw_request", "move_chat", "move_task", "mark_tracking", "settle_warning", "request_report_consent", "change_steps", "record_review_term", "record_standing", "propose_looks"}
AGAIN = {"prepare_upload", "new_work_link", "record_answer", "change_chat", "open_chat", "propose_decision", "create_task", "add_note", "suggest_memo_change", "start_watch", "report_check", "contact_user"}


class World:
    """One file with some of everything in it, made through the tools themselves."""

    def __init__(self, folder):
        self.now = NOW
        self.store = Store(Path(folder) / "db", lambda: {"elm", "lark"}, lambda: self.now)
        self.hooks, self.chats = Hooks(self.store, "https://x.example"), Chats(self.store, "the registration of {}".format)
        self.looks = Looks(Path(folder) / "looks", lambda: {who: f"the look registration of {who}" for who in ("elm", "lark")}, lambda: lambda who: "")
        self.mcp = build(self.store, self.hooks, self.chats, self.looks)
        self.chats.state()
        self.looks.save("lark", "the look registration of lark", {"color": "#1b7f4b"})
        held = self.chats.reserve("H-1", "a.txt", 1)
        self.chats.part_path(held["stored"]).write_bytes(b"a")
        self.chats.say("H-1", "하나", files=[self.chats.stage(held)["id"]]), self.chats.say("H-1", "둘"), self.chats.say("H-1", "셋", reply_to=1)
        self.branch = self.call("open_chat", title="셋에서", message=3)["id"]
        self.mine = self.call("create_task", title="내 일", goal="g", done_when="d", worker="elm", next_check=self.at(3))["task"]["id"]
        self.theirs = self.call("create_task", me="lark", title="맡길 일", goal="g", done_when="d", worker="elm")["task"]["id"]
        self.checked = self.call("create_task", title="검수할 일", goal="g", done_when="d", worker="lark", review=True)["task"]["id"]
        self.call("done", me="lark", task=self.checked, turn=1, outcome="completed", summary="s")
        self.call("save_memo", me="lark", title="남의 메모", body="b", tags=["x"]), self.call("save_memo", title="내 메모", body="b", tags=["x"])
        self.call("start_watch", title="가격", target="값", condition="내려가면", every_minutes=60, until=self.at(48))
        self.call("report_check", watch="W-1", ok=True)
        self.asked = self.call("contact_user", kind="question", about="색 고르기", text="무슨 색?")["contact"]
        self.side, self.other = (self.call("open_chat", title=t)["id"] for t in ("곁", "딴 곳"))
        self.call("propose_decision", task=self.mine, title="색", options=["가", "나"], reason="r", kind="choice")
        self.placed = self.chats.give("elm", "자리를 옮길 일")["task"]
        self.placed_msg = self.chats.show("H-1")["messages"][-1]["id"]
        self.shown = self.chats.give("elm", "보여 준 일")["task"]
        self.call("done", task=self.shown, turn=1, outcome="completed", summary="s")
        self.taken = self.chats.give("elm", "검수를 거둔 일. 결과는 내가 검수할게")["task"]
        src = self.chats.show("H-1")["messages"][-1]
        self.call("record_review_term", task=self.taken, turn=1, term="hold", source_message=src["id"],
                  quote=src["text"], quote_start=0, quote_end=len(src["text"]))
        self.call("done", task=self.taken, turn=1, outcome="completed", summary="s", evidence=["e"])
        self.call("withdraw_request", ref=self.taken, why="w", turn=2, next_action="a", next_check=self.at(3))
        self.command = "앞으로 이 갈래는 체크리스트 상시 검토 맡아 줘"
        self.chats.say(self.other, self.command, cards=[])
        self.source = self.chats.show(self.other)["messages"][-1]["id"]
        self.call("contact_user", kind="notice", about="정리", text="그 부분은 정리하겠습니다.")
        self.words = self.chats.show("H-1")["messages"][-1]["id"]
        # A pre-contract warning, restored by its user; no sentence is classified.
        with closing(self.store._connect()) as db:
            db.execute("UPDATE messages SET loose=1 WHERE id=?", (self.words,))
            db.commit()
        self.chats.flag(self.words)
        self.part = dict(chat="H-1", offset=0, data="YQ==", sha256=hashlib.sha256(b"a").hexdigest())
        self.drafts = [self.call("prepare_upload", chat="H-1", filename=n, size=1, sha256=self.part["sha256"])["file"] for n in ("a.txt", "b.txt")]
        self.call("append_upload", file=self.drafts[1], **self.part)

    def at(self, hours):
        return datetime.fromtimestamp(NOW + hours * 3600, timezone.utc)

    def call(self, name, me="elm", **args):
        run = self.mcp._tool_manager.get_tool(name).fn
        if "ctx" in inspect.signature(run).parameters:
            args["ctx"] = SimpleNamespace(request_context=SimpleNamespace(request=SimpleNamespace(scope={"assistant": me, "registration": f"the registration of {me}"})))
        return asyncio.run(run(**args))  # a registered tool is awaited: it runs on a thread

    def file(self):
        with closing(self.store._connect()) as db:
            records = list(db.iterdump())
        with closing(self.looks._connect()) as db:
            return records + list(db.iterdump())

    def examples(self):
        T, U, at = self.mine, self.theirs, self.at
        return {
            "inbox": [{}], "read_chat": [{"chat": "H-1"}], "search": [{"query": "일"}, {"include_closed": True}],
            "get_record": [{"ref": r} for r in (T, U, "M-1", "W-1", self.asked)],
            "reply": [dict(chat="H-1", messages=[1], result="answered", text="네"), dict(chat="H-1", messages=[1], result="noted"),
                      dict(chat="H-1", messages=[1], result="taking", text="할게요", title="새 일", done_when="d", next_check=at(3))],
            "ack": [dict(task=U, turn=1, next_check=at(2))], "reassign": [dict(task=U, to="lark", reason="r", summary="s")],
            "done": [dict(task=T, turn=1, outcome=o, summary="s") for o in ("completed", "not_completed")]
            + [dict(task=self.checked, turn=2, outcome=o, summary="s") for o in ("accepted", "returned", "cancelled")],
            "save_memo": [dict(title="내 메모", body="c", tags=["x"], memo="M-2", version=1), dict(title="새 메모", body="c", tags=["x"])],
            "read_looks": [{}],
            "propose_looks": [dict(changes=[LookChange(assistant="lark", seen=self.looks.readable(["lark"], set(), {})[0][3], color="#1f6fd6")], reason="r")],
            "list_attachments": [{}, {"chat": "H-1"}], "read_attachment": [{"file": "F-1"}],
            "append_upload": [dict(file=self.drafts[0], **self.part)],
            "finish_upload": [dict(chat="H-1", file=self.drafts[1])],
            "abort_upload": [dict(chat="H-1", file=self.drafts[0])],
            "read_steps": [{"chat": self.side}], "change_steps": [dict(chat=self.side, version=0, reason="r", changes=[StepChange(do="add", text="첫 걸음")])],
            "my_chats": [{}], "move_chat": [dict(chat=self.side, to=self.other, parent="H-1", last_move=0)],
            "move_task": [dict(task=self.placed, to=self.side, chat="H-1", turn=1, chat_move=0)],
            "mark_tracking": [dict(task=self.placed, turn=1, tracking=True)],
            "my_warnings": [{}, {"before": self.words}],
            "request_report_consent": [dict(task=self.taken, turn=3, text="검수 없이 알려도 될까요?")],
            "record_review_term": [dict(task=self.placed, turn=1, term="hold", source_message=self.placed_msg, quote="자리를 옮길 일", quote_start=0, quote_end=8, scope="task")],
            "record_standing": [dict(action="create", chat=self.other, title="상시 역할", role="계속 보기", source_message=self.source, quote=self.command, quote_start=0, quote_end=len(self.command))],
            "read_context": [{"chat": self.branch}, {"chat": self.branch, "cursor": 1}, {"chat": self.branch, "message": 1}, {"chat": self.side}],
            "look_back": [{"chat": self.branch}, {"chat": "H-1", "query": "하나"}],
            "settle_warning": [dict(message=self.words, seen=self.chats.warnings("elm")["warnings"][0]["seen"], how=how, reason="r", **more) for how, more in (("tracked", {"work": self.mine}), ("tracked", {"work": "W-1"}))],
            "end_watch": [dict(watch="W-1", reason="r")], "succeed": [dict(retired="lark", successor="elm", user_quote="넘겨")],
            "withdraw_decision": [dict(decision="D-1", why="w"), dict(decision="D-1", why="w", options=["다", "라"])],
            "withdraw_request": [dict(ref=self.asked, why="w"), dict(ref=self.shown, why="w", turn=2, next_action="a", next_check=at(3))],
        }


class Hints(unittest.TestCase):
    def world(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        return World(folder.name)

    def test_every_tool_says_all_four(self):
        tools = {t.name: t.annotations for t in asyncio.run(self.world().mcp.list_tools())}
        self.assertEqual(set(tools), ONCE | AGAIN)  # a new tool has to be thought about here
        for name, a in tools.items():
            with self.subTest(name):
                self.assertIsNotNone(a)
                self.assertEqual((a.readOnlyHint, a.destructiveHint, a.idempotentHint, a.openWorldHint), (name in READ, name in DESTROY, name in ONCE, False))

    def test_reading_changes_nothing_even_when_a_watch_ran_out(self):
        for later in (0, 72 * 3600):
            w = self.world()
            w.now += later
            before = w.file()
            for name in READ:
                for args in w.examples()[name]:
                    if name == "succeed":
                        with self.assertRaisesRegex(Refused, "비서 메뉴"):
                            w.call(name, **args)
                    else:
                        w.call(name, **args)
                    self.assertEqual(w.file(), before, (name, args, later))
        w.store.settle()
        self.assertNotEqual(w.file(), before)  # there was something to settle, and reading left it alone

    def test_the_file_refuses_a_write_while_reading(self):
        with self.assertRaisesRegex(Exception, "readonly"):
            self.world().store._look(lambda db, now: db.execute("DELETE FROM memos"))

    def test_the_rest_do_change_something_and_the_same_call_again_does_not(self):
        cases = self.world().examples()
        self.assertEqual(set(cases), ONCE)
        for name in ONCE - READ:
            for i in range(len(cases[name])):
                with self.subTest(name, i=i):
                    w = self.world()
                    args, before = w.examples()[name][i], w.file()
                    w.call(name, **args)
                    once = w.file()
                    self.assertNotEqual(once, before)
                    for _ in range(2):
                        w.now += 60
                        try:
                            w.call(name, **args)
                        except Refused:
                            pass
                        self.assertEqual(w.file(), once)


if __name__ == "__main__":
    unittest.main()
