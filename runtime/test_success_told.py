"""A real success of work the user asked for is told and closed by default. All words and names are made up.

Telling is the assistant's end of the work (`completed`): never the user's acceptance, and no permission to do anything.
What keeps a result for the user is their own hold, and what of this very work still waits."""

from contextlib import closing
from datetime import datetime, timedelta, timezone
import unittest

from store import Refused, USER
from test_chat import ChatCase
import test_server
import test_ui
from test_contracts import EXTERNAL, PLAN, result

SUMMARY, PROOF = "합성 표를 채웠습니다", ["합성 표 세 개"]


class ToldCase(ChatCase):
    def work(self, plan=None, text="보고서 정리해 줘", chat=None):
        """A task the user asked for, with or without the contract it was taken on with."""
        h, m = self.say(text, chat=chat)
        more = plan and dict(contract=dict(v=1, responsibility="take", plan=plan), report_only=plan["review"] == "report")
        task = self.c.reply("elm", h, [m], "정리할게요.", "taking", "보고서 정리", "표 세 개를 채움", self.at(3), **(more or {}))["task"]["id"]
        return task, h, m

    def done(self, task, **changes):
        args = dict(me="elm", task=task, turn=self.s.get(task)["turn"], outcome="completed", summary=SUMMARY, evidence=PROOF) | changes
        return self.c.done(**args)

    def told(self, task, **changes):
        try:
            out = self.done(task, **changes)
        except Refused as held:
            self.fail(f"not told: {held}")
        record = self.c.task(task)
        self.assertEqual((record.get("result"), record["state"]), ("completed", "closed"))  # never `accepted`: the user was not asked
        end = record["history"][-1]
        self.assertEqual((end["action"], end["actor"], end["report_message"]), ("끝냄", "elm", out["message"]))
        self.assertNotIn("authorization", end)
        self.assertNotIn(task, [i["task"]["id"] for i in self.c.state()["mine"] if i.get("task")])
        return out

    def kept(self, task, **changes):
        """Neither way of finishing closes it: the explicit report is refused without a trace, a plain done goes to the user or is refused."""
        before = self.rows()
        with self.assertRaises(Refused):
            self.done(task, report_only=True, **changes)
        self.assertEqual(self.rows(), before)
        try:
            self.done(task, **changes)
        except Refused:
            self.assertEqual(self.rows(), before)
        self.assertIsNone(self.c.task(task).get("result"))
        self.assertFalse([e for e in self.c.task(task)["history"] if e.get("report_message")])


class ByDefault(ToldCase):
    def test_what_the_assistant_itself_wrote_or_left_out_holds_nothing(self):
        cases = (("no contract", None, False), ("planned as required", PLAN | dict(review="required"), False),
                 ("planned as unknown", PLAN | dict(review="unknown"), False), ("planned as required, result contract", PLAN | dict(review="required"), True),
                 ("outside work with no objective or attestation", EXTERNAL | dict(review="unknown") | dict(objective=None), True))
        for name, plan, typed in cases:
            with self.subTest(name):
                self.setUp()
                plan = plan and {k: v for k, v in plan.items() if v is not None}
                task, h, m = self.work(plan)
                out = self.told(task, **(dict(contract=result(m, scope=plan["scope"])) if typed else {}))
                self.assertEqual(self.c.show(h)["messages"][-1]["id"], out["message"])

    def test_what_was_listed_to_look_at_stays_in_the_record_and_asks_for_nothing(self):
        task, _, _ = self.work()
        self.told(task, check=["합계"], accept_if="표 세 개가 있으면")
        end = self.c.task(task)["history"][-1]
        self.assertEqual((end["check"], end["accept_if"]), (["합계"], "표 세 개가 있으면"))

    def test_notices_notes_and_a_next_action_after_the_evidence_do_not_undo_it(self):
        task, _, _ = self.work()
        self.s.note("elm", task, "합성 대조", PROOF, SUMMARY)
        self.c.contact("elm", "notice", "진행", "정리를 마쳤어요", task)
        self.s.note("elm", task, "정리 중", next_action="알리기", next_check=self.at(4))
        self.told(task)

    def test_no_separate_note_is_needed(self):
        task, _, _ = self.work()
        self.assertFalse([e for e in self.c.task(task)["history"] if e["action"] == "기록"])
        self.told(task)

    def test_words_that_name_no_work_and_answer_nothing_of_it_do_not_hold_it(self):
        task, h, _ = self.work()
        other = self.say("점심 뭐 먹지", chat=h)[1]
        self.told(task)
        self.assertIn(other, [m["id"] for m in self.c.read(h)["waiting"]])  # it still waits for its answer

    def test_words_nobody_recorded_as_a_hold_hold_nothing(self):
        task, h, _ = self.work()
        said = self.say("결과는 내가 검수할게", chat=h)[1]
        self.c.reply("elm", h, [said], "네.", "answered")
        self.assertIn(said, [x.get("source_message") for x in self.c.about(task)["review_terms"]["pending_inputs"]])  # offered for recording
        self.told(task)

    def test_the_report_answers_the_words_it_was_asked_in_and_resumes_a_completed_branch(self):
        branch = self.c.start("elm", "합성 갈래 시작", title="합성")["id"]
        self.c.reply("elm", branch, [self.c.read(branch)["waiting"][-1]["id"]], "네.", "noted")
        task, _, m = self.work(PLAN, chat=branch)
        self.classify(task)
        preview = self.c.completion_preview(branch)
        done = self.c.set_completion(USER, branch, True, preview["completion"]["version"], preview["witness"])
        out = self.told(task, contract=result(m))
        self.assertEqual(self.c.show(branch)["messages"][-1]["reply_to"], [m])
        now = self.c.completion_state(branch)
        self.assertEqual((now["completed"], now["version"] > done["version"]), (False, True))
        with closing(self.s._connect()) as db:
            self.assertEqual([r[0] for r in db.execute("SELECT parent FROM reply_sources WHERE message=?", (out["message"],))], [m])


class Kept(ToldCase):
    def test_the_users_own_hold_keeps_it(self):
        for how in ("button", "their words"):
            with self.subTest(how):
                self.setUp()
                task, h, _ = self.work()
                if how == "button":
                    self.c.act(task, 1, "review_term", term="hold")
                else:
                    said = self.say(f"{task}은 내가 검수할게", chat=h)[1]
                    self.c.reply("elm", h, [said], "네.", "answered")
                    self.classify(task, "hold", message=said)
                self.kept(task)
                self.assertEqual(self.c.task(task)["holder"], USER)  # the plain done handed it in

    def test_what_of_this_work_still_waits_keeps_it(self):
        def decision(task, h):
            self.c.propose("elm", task, "어느 달부터?", ["1월", "3월"], "", "합성 이유")

        def question(task, h):
            self.c.contact("elm", "question", "기준", "몇 건?", task)

        def permission(task, h):
            self.c.contact("elm", "question", "공개", "공개해도 될까요?", task, asks="permission")

        def subtask(task, h):
            self.s.create_task("elm", "하위", "합성", "끝", "lark", parent=task)

        def words_on_it(task, h):
            self.c.say(h, "표를 하나 더", task)

        def words_naming_it(task, h):
            self.say(f"{task}에 표를 하나 더", chat=h)

        def reply_to_its_request(task, h):
            asked = self.c.about(task)["asked"][0]["id"]
            self.c.say(h, "그리고 하나 더", reply_to=asked)

        for leave in (decision, question, permission, subtask, words_on_it, words_naming_it, reply_to_its_request):
            with self.subTest(leave.__name__):
                self.setUp()
                task, h, _ = self.work()
                leave(task, h)
                self.kept(task)

    def test_what_came_back_or_was_opened_again_is_told_only_with_something_new(self):
        task, _, _ = self.work()
        self.handed_in("elm", task, 1, "completed", SUMMARY, PROOF)
        self.c.act(task, 2, "return", "하나 더 넣어 줘")
        self.assertEqual(self.done(task)["task"].get("holder"), USER)  # the same once more is shown, not told
        turn = self.s.get(task)["turn"]
        self.c.act(task, turn, "return", "아직이야")
        for said in self.c.read(self.home["elm"])["waiting"]:
            self.c.reply("elm", self.home["elm"], [said["id"]], "네.", "answered", task=task)
        self.told(task, evidence=PROOF + ["새로 확인한 표"])
        with closing(self.s._connect()) as db:
            turn = db.execute("SELECT turn FROM tasks WHERE id=?", (int(task[2:]),)).fetchone()[0]
        self.c.act(task, turn, "reopen", "한 줄 더")
        for said in self.c.read(self.home["elm"])["waiting"]:
            self.c.reply("elm", self.home["elm"], [said["id"]], "네.", "answered", task=task)
        self.assertEqual(self.done(task, evidence=PROOF + ["새로 확인한 표"])["task"].get("holder"), USER)

    def test_unfinished_and_unevidenced_results_and_work_between_assistants_are_as_before(self):
        task, _, _ = self.work()
        out = self.done(task, outcome="not_completed", summary="자료가 없어요", evidence=[])
        self.assertEqual((out["task"]["holder"], out["task"]["state"]), (USER, "open"))
        task, _, _ = self.work()
        self.assertEqual(self.done(task, evidence=[])["task"]["holder"], USER)
        task = self.s.create_task("lark", "검토 받을 일", "합성", "끝", "elm", review=True)["task"]["id"]
        before = sum(len(self.c.show(c["id"])["messages"]) for c in self.c.state()["chats"])
        self.assertEqual(self.done(task)["task"]["holder"], "lark")
        self.assertEqual(sum(len(self.c.show(c["id"])["messages"]) for c in self.c.state()["chats"]), before)


class Wire(unittest.TestCase):
    """The same default through the tools an assistant really calls, against the real process."""
    setUpClass = classmethod(test_server.Live.setUpClass.__func__)
    call, ok, browser = test_server.Live.call, test_server.Live.ok, test_server.Live.browser

    def test_a_plain_done_tells_a_success_and_the_users_words_still_keep_one(self):
        client = self.browser()
        say = lambda chat, **data: client.post("/api/say/" + chat, json=data, headers={"Origin": self.url}).raise_for_status()
        chat = self.ok("elm", "open_chat", title="합성 종결")["id"]

        def take(text):
            say(chat, text=text)
            m = self.ok("elm", "read_chat", chat=chat)["waiting"][-1]["id"]
            return self.ok("elm", "reply", chat=chat, messages=[m], result="taking", text="할게요.", title="합성 표", done_when="표 세 개",
                           next_check="2099-01-01T09:00:00Z", contract=dict(v=1, responsibility="take", plan=PLAN | dict(review="required"))), m

        finish = lambda task, **more: ("done", dict(task=task, turn=1, outcome="completed", summary=f"{task} 합성 결과", evidence=PROOF) | more)
        task = take("합성 표를 채워 줘")[0]["task"]["id"]
        self.assertEqual(self.ok("elm", finish(task)[0], **finish(task)[1])["task"]["result"], "completed")
        self.assertNotIn("authorization", self.ok("elm", "get_record", ref=task)["history"][-1])
        shown = client.get("/api/chats/" + chat).json()
        self.assertEqual((shown["messages"][-1]["text"], shown["results"]), (f"{task} 합성 결과", []))

        taken, asked = take("합성 표를 하나 더 채워 줘. 결과는 내가 검수할게")
        held = taken["task"]["id"]
        item = next(x for x in self.ok("elm", "get_record", ref=held)["review_terms"]["pending_inputs"] if x["source_message"] == asked)
        self.ok("elm", "record_review_term", task=held, turn=1, term="hold", source_message=asked, quote=item["text"], quote_start=0, quote_end=len(item["text"]))
        self.assertTrue(self.call("elm", finish(held, report_only=True))[0].isError)
        # handing planned work to review states its result contract, as before; telling a success does not ask for one
        self.assertTrue(self.call("elm", finish(held))[0].isError)
        stated = finish(held, contract=result(asked))
        self.assertEqual(self.ok("elm", stated[0], **stated[1])["task"]["holder"], USER)

        waiting = take("합성 표를 마지막으로 채워 줘")[0]["task"]["id"]
        say(chat, text=f"{waiting}에 하나 더", task=waiting)
        self.assertTrue(self.call("elm", finish(waiting, report_only=True))[0].isError)
        m = self.ok("elm", "read_chat", chat=chat)["waiting"][-1]["id"]
        self.ok("elm", "reply", chat=chat, messages=[m], result="answered", text="넣을게요.", task=waiting)
        self.assertEqual(self.ok("elm", finish(waiting)[0], **finish(waiting)[1])["task"]["result"], "completed")


class Screen(test_ui.Page):
    def test_a_told_success_is_in_the_conversation_and_only_a_held_one_waits_as_a_card(self):
        chat = next(c["id"] for c in self.c.state()["chats"] if c["who"] == "elm")
        tasks = []
        for title in ("합성 표 하나", "합성 표 둘"):
            self.c.say(chat, title)
            m = self.c.read(chat)["waiting"][-1]["id"]
            tasks.append(self.c.reply("elm", chat, [m], "할게요.", "taking", title, "끝", datetime.now(timezone.utc) + timedelta(hours=3))["task"]["id"])
        told, held = tasks
        self.c.act(held, 1, "review_term", term="hold")
        for task in tasks:
            self.c.done("elm", task, 1, "completed", f"{task} 합성 결과", ["합성 근거"])
        for engine, browser in (("chromium", self.browser), ("webkit", self.play.webkit.launch())):
            for width in (390, 1280):
                with self.subTest(engine=engine, width=width):
                    context = browser.new_context(viewport={"width": width, "height": 850}, has_touch=width < 500, is_mobile=width < 500)
                    page, errors = context.new_page(), []
                    page.on("pageerror", lambda error: errors.append(str(error)))
                    page.set_default_timeout(8000)
                    page.goto(self.url + f"#chat/{chat}")
                    page.locator(".bubble", has_text=f"{told} 합성 결과").first.wait_for()
                    accept = page.get_by_role("button", name="수락하고 끝내기")
                    accept.first.wait_for()
                    self.assertEqual(accept.count(), 1)  # the held one alone
                    page.goto(self.url + f"#task/{told}")
                    page.get_by_text(f"{told} 합성 결과").first.wait_for()
                    self.assertEqual(page.get_by_role("button", name="수락하고 끝내기").count(), 0)
                    self.assertEqual(errors, [])
                    context.close()
            if engine == "webkit":
                browser.close()


if __name__ == "__main__":
    unittest.main()
