"""Work asked for in one conversation and put straight into a branch that started from those words (`destination`).
All words and names are made up. The screens need playwright and Chrome, the rest does not."""

from contextlib import closing
from datetime import datetime, timedelta, timezone
import threading
import unittest

from chat import Chats
from store import Refused, USER
from test_chat import ChatCase, ended_as_before
import test_server
from test_ui import Page, sync_playwright


class Placing(ChatCase):
    """above: a branch in which the user asks. there: a branch the assistant opened from those very words."""

    def setUp(self):
        super().setUp()
        self.above = self.c.start("elm", "살림 이야기", title="살림")["id"]
        self.word = self.c.read(self.above)["waiting"][-1]["id"]
        self.c.reply("elm", self.above, [self.word], "네", "noted")
        self.word = self.ask(self.above, "가계부를 따로 정리해 줘")
        self.there = self.branch(self.word, "가계부")

    def ask(self, chat, text, **more):
        self.c.say(chat, text, **more)
        return self.c.read(chat)["waiting"][-1]["id"]

    def branch(self, message, title, who="elm"):
        return self.c.open(who, title, message=message)["id"]

    def register(self, words=None, destination=None, title="가계부 정리", **more):
        return self.c.register(more.pop("me", "elm"), words or [self.word], title, more.pop("goal", "가계부를 정리"), "표가 채워짐", "elm",
                               next_check=self.at(5), destination=self.there if destination is None else destination, **more)

    def table(self, name, where="1", *args):
        with closing(self.s._connect()) as db:
            return [dict(r) for r in db.execute(f"SELECT * FROM {name} WHERE {where} ORDER BY rowid", args)]

    def chat_of(self, task):
        return f"H-{self.table('tasks', 'id=?', int(task[2:]))[0]['chat']}"

    def said(self):
        return self.table("messages"), self.table("reply_edges")

    def unchanged(self, words, call, *args, **more):
        before = self.rows()
        self.refused(words, call, *args, **more)
        self.assertEqual(self.rows(), before)


class Where(Placing):
    def test_the_task_is_in_the_branch_and_the_words_stay_as_they_were(self):
        before = self.said()
        out = self.register()
        task = out["task"]["id"]
        self.assertEqual((out["created"], out["task_chat"], self.chat_of(task)), (True, self.there, self.there))
        self.assertEqual(self.said(), before)  # who said what, when, how it was handled and what answered what
        above, there = self.c.show(self.above), self.c.show(self.there)
        self.assertEqual((above["own"], above["decisions"], above["results"], above["questions"]), ([], [], [], []))
        self.assertEqual(there["own"], [task])
        line = next(m for m in above["messages"] if m["id"] == self.word)  # the way from the words to the work
        self.assertEqual((line["noted"], line["threads"], above["tasks"][task]["chat"]), ([task], [self.there], self.there))
        self.assertEqual(there["tasks"][task]["origin"], {"chat": self.above, "message": self.word})
        self.assertEqual(self.c.about(task)["asked"][0]["chat"], self.above)
        chats = {c["id"]: c for c in self.c.state()["chats"]}
        self.assertEqual((chats[self.above]["active"], chats[self.there]["active"]), (0, 1))
        read = self.c.read(self.above, me="elm")
        self.assertNotIn("tasks", read)
        self.assertEqual(read["waiting"][-1]["registered"], [{"task": task, "chat": self.there}])
        self.assertEqual([t["id"] for t in self.c.read(self.there, me="elm")["tasks"]], [task])
        self.assertNotIn("registered", self.c.read(self.above)["waiting"][-1])
        self.refused("내 대화가 아닙니다", self.c.read, self.above, me="lark")
        self.assertIn("갈래에 등록", self.actions(task))
        self.assertEqual([(p["task"], f"H-{p['chat']}", f"H-{p['source']}", p["message"]) for p in self.table("placed")], [(int(task[2:]), self.there, self.above, self.word)])
        self.assertEqual(len(self.table("chats")), 3 + 2)  # three base ones and the two made above: no branch is made for it

    def test_the_answer_stays_with_the_words_and_everything_about_the_work_goes_to_the_branch(self):
        task = self.register()["task"]["id"]
        self.c.reply("elm", self.above, [self.word], "가계부 갈래에서 정리해 알려드릴게요.", "answered", task=task)
        answer = self.c.show(self.above)["messages"][-1]
        self.assertEqual((answer["from"], answer["reply_to"], answer["task"]), ("elm", [self.word], task))
        above = lambda: (self.c.show(self.above), {c["id"]: c for c in self.c.state()["chats"]}[self.above]["turns"])
        quiet = above()[0]["messages"]

        decision = self.c.propose("elm", task, "어느 달부터?", ["1월", "3월"], "", "이유")["decision"]["id"]
        self.c.contact("elm", "question", "통장", "어느 통장인가요?", task)
        shown = self.c.show(self.there)
        self.assertEqual(([d["id"] for d in shown["decisions"]], [q["ref"] for q in shown["questions"]]), ([decision], [task]))
        state = self.c.state()
        self.assertEqual({(i["kind"], i.get("chat") or i["task"]["chat"]) for i in state["mine"]}, {("decision", self.there), ("question", self.there)})
        page, turns = above()
        self.assertEqual((page["messages"], page["decisions"], page["questions"], turns), (quiet, [], [], 0))

        self.c.decide(decision, "3월")
        word = next(m["id"] for m in self.c.read(self.there)["waiting"] if m["text"].endswith("3월"))
        self.c.answer("C-1", "첫 통장")
        replied = [m["id"] for m in self.c.read(self.there)["waiting"]]
        self.c.reply("elm", self.there, replied, "그렇게 할게요.", "answered", task=task)
        self.assertIn(word, replied)
        self.handed_in("elm", task, 1, "completed", "표 셋을 채움", ["근거"], ["합계"])
        self.assertEqual([r["task"] for r in self.c.show(self.there)["results"]], [task])
        self.assertEqual([(i["kind"], i["task"]["chat"]) for i in self.c.state()["mine"]], [("result", self.there)])
        self.now += 60

        self.ask(self.above, "다른 얘기인데 장보기는?")  # talk above is not talk about the result
        self.assertNotIn("review_talk", self.c.state()["mine"][0]["task"])
        talk = self.ask(self.there, "합계가 왜 그래?")
        ended_as_before(self.c, task, talk)
        self.assertEqual(self.c.state()["moving"][0]["review_talk"], [talk])
        self.unchanged("어느 검수에 대한 말인지", self.c.reply, "elm", self.above, [], "설명", "answered", task=task, review_action="request", review_turn=2)
        self.c.reply("elm", self.there, [talk], "이자가 빠졌어요.", "answered", task=task, review_action="explain", review_turn=2)
        self.c.reply("elm", self.there, [], "이제 검수해 주세요.", "answered", task=task, review_action="request", review_turn=2)
        self.unchanged("새로 바뀌었습니다", self.c.act, task, 2, "return", "이자도 넣어 줘")  # a page that does not name the new card
        self.c.act(task, 2, "return", "이자도 넣어 줘", card=self.c.task(task)["review_card"])
        self.c.done("elm", task, 3, "completed", "이자까지 채움", ["근거"], ["합계"])
        self.c.act(task, 4, "accept")
        self.c.act(task, 4, "reopen", "한 줄 더")
        self.assertEqual((self.chat_of(task), self.c.show(self.there)["own"], self.c.show(self.above)["own"]), (self.there, [task], []))
        self.assertEqual((self.c.show(self.above)["results"], above()[1]), ([], 0))

    def test_taking_the_words_with_a_reply_puts_the_work_there_and_the_reply_here(self):
        out = self.c.reply("elm", self.above, [self.word], "정리해 둘게요.", "taking", "가계부 정리", "표가 채워짐", self.at(5), destination=self.there)
        task = out["task"]["id"]
        self.assertEqual((out["chat"], out["task_chat"], self.chat_of(task)), (self.above, self.there, self.there))
        words = self.c.show(self.above)["messages"]
        asked = next(m for m in words if m["id"] == self.word)
        self.assertEqual((asked["how"], asked["task"], asked["noted"]), ("taken", task, []))
        self.assertEqual((words[-1]["from"], words[-1]["reply_to"]), ("elm", [self.word]))
        self.assertEqual([m["text"] for m in self.c.show(self.there)["messages"]], [])  # said once, in one place
        self.assertEqual((self.c.show(self.above)["own"], self.c.show(self.there)["own"]), ([], [task]))
        self.assertEqual(self.c.read(self.above, me="elm")["recent"][-2]["registered"], [{"task": task, "chat": self.there}])
        self.unchanged("이미 처리한", self.c.reply, "elm", self.above, [self.word], "한 번 더", "taking", "또", "끝", self.at(5), destination=self.there)

    def test_without_a_destination_nothing_is_different(self):
        task = self.register(destination="")
        self.assertEqual((self.chat_of(task["task"]["id"]), self.table("placed"), "task_chat" in task), (self.above, [], False))
        other = self.ask(self.above, "장보기 목록도")
        out = self.c.reply("elm", self.above, [other], "네", "taking", "장보기", "끝", self.at(5))
        self.assertEqual((self.chat_of(out["task"]["id"]), "task_chat" in out), (self.above, False))
        self.assertNotIn("registered", str(self.c.read(self.above, me="elm")))

    def test_words_said_in_the_branch_itself_need_no_proof(self):
        word = self.ask(self.there, "이 갈래에서 영수증도 모아 줘")
        task = self.register([word], title="영수증")["task"]["id"]
        self.assertEqual((self.chat_of(task), self.table("placed")), (self.there, []))
        both = self.register([self.word, word], title="둘 다")["task"]["id"]
        self.assertEqual((self.chat_of(both), self.table("placed")[0]["message"]), (self.there, self.word))


class Proof(Placing):
    def no(self, destination, words=None, why="시작한 갈래가 아니라"):
        self.unchanged(why, self.register, words, destination)
        word = (words or [self.word])[0]
        chat = f"H-{self.table('messages', 'id=?', word)[0]['chat']}"
        if len(words or [word]) == 1 and not self.table("messages", "id=?", word)[0]["handled_at"]:
            self.unchanged(why, self.c.reply, "elm", chat, [word], "네", "taking", "다른 이름", "끝", self.at(5), destination=destination)

    def test_only_where_the_branch_first_started_counts(self):
        other = self.ask(self.above, "장보기도 따로")
        sibling = self.branch(other, "장보기")
        self.no(sibling)
        inside = self.ask(self.there, "더 잘게 나누자")
        self.no(self.branch(inside, "손자 갈래"))  # below the right one is not the right one
        self.no(self.c.start("elm", "시작한 말이 없는 갈래", parent=self.above, title="빈 시작")["id"])
        self.no(self.c.start("elm", "같은 말이지만 새로 쓴 갈래: 가계부를 따로 정리해 줘", parent=self.above, title="베낌")["id"])
        self.no(self.above, [inside])  # nor the one above the words: it did not start from them

    def test_another_assistant_the_base_and_what_is_not_there(self):
        theirs = self.c.start("lark", "남의 갈래", title="남")["id"]
        for destination, why in ((theirs, "lark의 대화"), (self.home["lark"], "lark의 대화"), (self.home["elm"], "갈래만"), ("H-999", "없는 기록"), ("T-1", "H-번호"), ("새 갈래", "H-번호")):
            with self.subTest(destination):
                self.no(destination, why=why)
        self.unchanged("내 대화에서 사용자가 한 말", self.c.register, "lark", [self.word], "남의 일", "g", "d", "lark", next_check=self.at(5), destination=theirs)

    def test_one_put_away_is_not_opened_for_it(self):
        self.c.change(USER, self.there, archived=True)
        self.no(self.there, why="보관한 갈래")
        self.c.change(USER, self.there, archived=False)
        self.assertTrue(self.register()["created"])

    def test_a_moved_branch_keeps_its_proof_and_the_line_of_a_move_is_none(self):
        elsewhere = self.c.start("elm", "딴 이야기", title="딴 곳")["id"]
        late = self.ask(elsewhere, "여기 아래로 올 갈래가 있어")
        self.c.move(self.there, elsewhere, self.above, 0)
        line = self.c.show(elsewhere)["messages"][-1]
        self.assertEqual((line["from"], self.c.read(self.there)["started_from"]["chat"]), ("system", elsewhere))
        self.no(self.there, [late])  # where it hangs now says nothing
        self.unchanged("내 대화에서 사용자가 한 말", self.register, [line["id"]])
        task = self.register()["task"]["id"]
        self.assertEqual(self.chat_of(task), self.there)
        self.c.move_back(self.there, 1)
        self.assertEqual((self.chat_of(task), self.c.show(self.above)["own"]), (self.there, []))

    def test_an_explicit_reply_to_the_words_is_one_step_and_no_more(self):
        first, second = self.ask(self.above, "보험 비교해 줘"), self.ask(self.above, "금요일까지면 돼")
        self.c.reply("elm", self.above, [first, second], "살펴봤어요.", "noted")
        answer = self.c.show(self.above)["messages"][-1]
        self.assertEqual((answer["from"], answer["reply_to"]), ("elm", [first, second]))
        branch = self.branch(answer["id"], "보험")
        unrelated = self.ask(self.above, "상관없는 말")
        self.no(branch, [unrelated])
        self.no(branch, [first, unrelated])  # every one of the words has to be linked
        task = self.register([first, second], branch, "보험 비교")["task"]["id"]
        self.assertEqual(self.chat_of(task), branch)

        go = self.ask(self.above, "그거 따로 하자", reply_to=unrelated)  # the user's own link counts the same
        follow = self.branch(go, "따로")
        self.assertEqual(self.chat_of(self.register([unrelated], follow, "따로 하기")["task"]["id"]), follow)

        again = self.ask(self.above, "그 답에 또 답", reply_to=go)  # two steps away from `unrelated`
        self.no(self.branch(again, "두 걸음"), [unrelated])

    def test_a_reply_that_names_no_link_proves_nothing(self):
        self.c.contact("elm", "notice", "진행", "살펴보는 중이에요.", chat=self.above)
        notice = self.c.show(self.above)["messages"][-1]
        self.assertNotIn("reply_to", notice)
        self.no(self.branch(notice["id"], "알림에서"))  # nothing the assistant says by itself stands for the request

    def test_answers_questions_and_buttons_are_no_request(self):
        task = self.register(destination="")["task"]["id"]
        decision = self.c.propose("elm", task, "언제?", ["오늘", "내일"], "", "이유")["decision"]["id"]
        self.c.ask(decision, "왜 물어?")
        back = self.c.read(self.above)["waiting"][-1]["id"]
        self.c.reply("elm", self.above, [back], "일정 때문이에요.", "answered")
        self.c.decide(decision, "오늘", despite=[back])
        chosen = self.c.read(self.above)["waiting"][-1]["id"]
        for word in (back, chosen):
            self.unchanged("근거가 되지 않습니다", self.register, [word], self.branch(word, f"갈래 {word}"), "새 일")

    def test_a_branch_that_went_to_another_assistant_is_not_mine(self):
        self.c.say(self.there, "이 일만 하는 갈래")
        task = self.register([self.c.read(self.there)["waiting"][-1]["id"]], title="넘길 일")["task"]["id"]
        self.s.reassign("elm", task, "lark", "이유", "상황")
        self.c.state()
        self.assertEqual(self.table("chats", "id=?", int(self.there[2:]))[0]["who"], "lark")
        self.unchanged("lark의 대화", self.register, title="넘어간 갈래에")


class Once(Placing):
    def test_the_same_request_again_makes_nothing_and_moves_nothing(self):
        task = self.register()["task"]["id"]
        for destination in (self.there, "", self.branch(self.word, "가계부 둘")):
            before = self.rows()
            again = self.register(destination=destination)
            self.assertEqual((again["created"], again["task"]["id"], self.rows()), (False, task, before))
        self.c.shift(task, self.above, self.there, 1, 0)  # the user moved it: asking again does not take it back
        before = self.rows()
        again = self.register()
        self.assertEqual((again["created"], again["task_chat"], self.chat_of(task), self.rows()), (False, self.above, self.above, before))

    def test_no_second_card_for_words_that_already_have_one_elsewhere(self):
        task = self.register(destination="")["task"]["id"]
        self.unchanged(f"이미 {task}\\({self.above}\\)", self.register, title="가계부 정돈")
        self.unchanged(f"이미 {task}", self.c.reply, "elm", self.above, [self.word], "네", "taking", "가계부 정돈", "끝", self.at(5), destination=self.there)
        before = self.rows()
        same = self.register()
        self.assertEqual((same["created"], same["task_chat"], self.rows()), (False, self.above, before))

    def test_several_jobs_in_one_message_put_the_branch_one_first(self):
        there = self.register()["task"]["id"]
        here = self.register(destination="", title="가계부와 함께 말한 다른 일", goal="다른 목적")
        self.assertTrue(here["created"])  # as before: only a destination is looked at this closely
        self.assertEqual((self.chat_of(there), self.chat_of(here["task"]["id"])), (self.there, self.above))

    def test_words_already_answered_can_still_be_registered_but_never_twice_under_one_name(self):
        self.c.reply("elm", self.above, [self.word], "들었어요.", "noted")
        self.unchanged("이미 처리한", self.c.reply, "elm", self.above, [self.word], "맡을게요", "taking", "가계부", "끝", self.at(5), destination=self.there)
        task = self.register()["task"]["id"]
        self.assertEqual(self.c.state()["moving"][0]["requester"], USER)
        self.handed_in("elm", task, 1, "completed", "끝냄", ["근거"])
        self.c.act(task, 2, "accept")
        for destination in (self.there, self.branch(self.word, "또 다른 갈래")):
            before = self.rows()
            again = self.register(destination=destination)
            self.assertEqual((again["created"], again["task"]["id"], again["task"]["result"], self.rows()), (False, task, "accepted", before))

    def test_eight_at_once_make_one(self):
        made = []
        threads = [threading.Thread(target=lambda: made.append(self.register())) for _ in range(8)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual((sorted(m["created"] for m in made), len(self.table("tasks")), len(self.table("placed"))), ([False] * 7 + [True], 1, 1))

    def test_taking_and_registering_at_once_leave_one_card(self):
        for turn in range(6):
            word = self.ask(self.above, f"동시에 맡길 일 {turn}")
            branch, made, refused = self.branch(word, f"동시 {turn}"), [], []

            def run(call):
                try:
                    made.append(call())
                except Refused as e:
                    refused.append(str(e))

            calls = (lambda: self.register([word], branch, f"동시 {turn}"),
                     lambda: self.c.reply("elm", self.above, [word], "네", "taking", f"동시 {turn}", "끝", self.at(5), destination=branch))
            threads = [threading.Thread(target=run, args=(c,)) for c in calls]
            [t.start() for t in threads]
            [t.join() for t in threads]
            tasks = self.table("tasks", "title=?", f"동시 {turn}")
            self.assertEqual((len(tasks), f"H-{tasks[0]['chat']}"), (1, branch))

    def test_putting_away_at_once_never_leaves_new_work_in_a_branch_put_away_unasked(self):
        for turn in range(8):
            word = self.ask(self.above, f"보관과 겹친 일 {turn}")
            branch, out = self.branch(word, f"겹침 {turn}"), {}

            def run(key, call):
                try:
                    out[key] = call()
                except Refused as e:
                    out[key] = e

            calls = (("made", lambda: self.register([word], branch, f"겹침 {turn}")), ("away", lambda: self.c.change("elm", branch, archived=True)))
            threads = [threading.Thread(target=run, args=c) for c in calls]
            [t.start() for t in threads]
            [t.join() for t in threads]
            away = self.table("chats", "id=?", int(branch[2:]))[0]["archived_at"]
            self.assertNotEqual(bool(away), bool(self.table("tasks", "title=?", f"겹침 {turn}")))

    def test_what_stops_halfway_leaves_nothing(self):
        def broken(*_):
            raise RuntimeError("made to fail")
        self.c._put_there = broken
        before = self.rows()
        with self.assertRaises(RuntimeError):
            self.register()
        with self.assertRaises(RuntimeError):
            self.c.reply("elm", self.above, [self.word], "네", "taking", "가계부 정리", "끝", self.at(5), destination=self.there)
        self.assertEqual(self.rows(), before)

    def test_where_it_was_put_stays_written(self):
        self.register()
        for sql in ("UPDATE placed SET chat=1", "DELETE FROM placed"):
            with self.assertRaisesRegex(Exception, "stays written"), closing(self.s._connect()) as db:
                db.execute(sql)


class Old(Placing):
    def test_a_file_opened_again_and_a_record_from_before(self):
        task = self.register()["task"]["id"]
        again = Chats(self.s)
        self.assertEqual((again.show(self.there)["own"], again.show(self.above)["own"]), ([task], []))

    def test_it_stays_behind_when_the_work_goes_to_another_assistant(self):
        word = self.ask(self.there, "예전 비서와 나눈 말")
        self.c.reply("elm", self.there, [word], "네", "noted")
        task = self.register()["task"]["id"]
        self.assertFalse(self.c.task(task)["goes_along"])
        self.s.reassign("elm", task, "lark", "이유", "상황")
        self.c.state()
        self.assertEqual((self.chat_of(task), self.table("chats", "id=?", int(self.there[2:]))[0]["who"]), (self.home["lark"], "elm"))


class Report(Placing):
    def answer(self, word, task):
        self.c.reply("elm", self.above, [word], "그 갈래에서 볼게요.", "answered", task=task)

    def take(self, **more):
        self.c.reply("elm", self.above, [self.word], "들었어요.", "noted")  # nothing older is left waiting
        word = self.ask(self.above, "환율을 찾아 줘")
        branch = self.branch(word, "환율")
        return word, branch, lambda: self.register([word], branch, "환율 찾기", goal="환율 확인", report_only=True, **more)

    def test_a_result_told_without_review_goes_to_the_branch(self):
        word, branch, register = self.take()
        task = register()["task"]["id"]
        self.unchanged("미답", self.c.done, "elm", task, 1, "completed", "오늘 환율을 확인함", ["근거"], report_only=True)  # as without a destination
        self.answer(word, task)
        self.classify(task)
        self.c.done("elm", task, 1, "completed", "오늘 환율을 확인함", ["근거"], report_only=True, contract=self.late(task))
        self.assertEqual([m["text"] for m in self.c.show(branch)["messages"]], ["오늘 환율을 확인함"])
        self.assertNotIn("오늘 환율을 확인함", str(self.c.show(self.above)["messages"]))

    def test_the_same_with_taking(self):
        word, branch, _ = self.take()
        task = self.c.reply("elm", self.above, [word], "네", "taking", "환율 찾기", "끝", self.at(5), report_only=True, destination=branch)["task"]["id"]
        self.classify(task)
        self.c.done("elm", task, 1, "completed", "오늘 환율을 확인함", ["근거"], report_only=True, contract=self.late(task))
        self.assertEqual(len(self.c.show(branch)["messages"]), 1)

    def test_wanting_to_judge_it_said_in_the_branch_before_the_work_was_made_still_counts(self):
        _, branch, register = self.take()
        word = self.ask(branch, "결과는 내가 확인할게")
        self.c.reply("elm", branch, [word], "네", "noted")
        task = register()["task"]["id"]
        self.assertIn(word, [x["source_message"] for x in self.c.about(task)["review_terms"]["pending_inputs"]])

    def test_what_is_said_about_it_where_it_was_asked_for_still_holds_the_report_back(self):
        word, _, register = self.take()
        task = register()["task"]["id"]
        self.answer(word, task)
        later = self.ask(self.above, f"{task}은 달러 말고 엔도")
        self.unchanged("미답", self.c.done, "elm", task, 1, "completed", "확인함", ["근거"], report_only=True)
        self.c.reply("elm", self.above, [later], "들었어요.", "noted")
        judged = self.ask(self.above, f"{task} 결과는 내가 확인할게")
        self.c.reply("elm", self.above, [judged], "들었어요.", "noted")
        self.classify(task, "hold", message=judged)
        self.unchanged("검수", self.c.done, "elm", task, 1, "completed", "확인함", ["근거"], report_only=True)

    def test_unanswered_words_about_it_in_the_branch_hold_the_report_back_and_others_do_not(self):
        word, branch, register = self.take()
        task = register()["task"]["id"]
        self.answer(word, task)
        about = self.ask(branch, f"{task}은 달러 말고 엔도")
        self.unchanged("미답", self.c.done, "elm", task, 1, "completed", "확인함", ["근거"], report_only=True)
        self.c.reply("elm", branch, [about], "엔도 볼게요.", "answered", task=task)
        other = self.ask(branch, "점심 뭐 먹지")  # names no work and answers nothing of it: it waits whatever becomes of the work
        self.assertEqual(self.c.done("elm", task, 1, "completed", "확인함", ["근거"], report_only=True)["task"]["result"], "completed")
        self.assertIn(other, [m["id"] for m in self.c.read(branch)["waiting"]])

    def test_consent_after_review_is_given_and_used_in_the_branch(self):
        task = self.register()["task"]["id"]
        self.c.reply("elm", self.above, [self.word], "네", "answered", task=task)
        judged = self.ask(self.above, "결과는 내가 검수할게")
        self.c.reply("elm", self.above, [judged], "네", "noted")
        self.classify(task, "hold", message=judged)
        self.c.done("elm", task, 1, "completed", "표를 채움", ["근거"])
        self.c.withdraw_request("elm", task, "다시 살핌", 2, "살피기", self.at(6))
        self.assertTrue(self.c.ask_report("elm", task, 3, "검수 없이 알려도 될까요?")["requested"])
        offer = self.c.task(task)["report_consent"]
        self.assertEqual(self.c.state()["consents"][0]["task"]["chat"], self.there)
        self.c.consent_report(task, 3, "same", offer["basis"], offer["seen"])
        self.c.done("elm", task, 3, "completed", "표를 채움", ["근거"], report_only=True)
        self.assertEqual(self.c.show(self.there)["messages"][-1]["text"], "표를 채움")
        self.assertEqual(len(self.c.show(self.above)["messages"]), 6)  # what was there, the answer, and the words that asked for a review


class Wire(unittest.TestCase):
    """The two tools over MCP, against the real process."""
    setUpClass = classmethod(test_server.Live.setUpClass.__func__)
    call, ok, browser = test_server.Live.call, test_server.Live.ok, test_server.Live.browser

    def test_the_field_is_offered_and_checked(self):
        tools = {t.name: t.inputSchema for t in self.call("elm")}
        for name in ("reply", "create_task"):
            self.assertIn("destination", tools[name]["properties"])
            self.assertNotIn("destination", tools[name].get("required", []))
        client = self.browser()
        send = lambda path, **data: client.post("/api/" + path, json=data, headers={"Origin": self.url}).json()
        above = send("chats", who="elm", text="지어낸 살림 이야기", title="살림")["id"]
        word = self.ok("elm", "read_chat", chat=above)["waiting"][-1]["id"]
        there = self.ok("elm", "open_chat", title="가계부", message=word)["id"]
        task = dict(title="가계부 정리", goal="g", done_when="d", worker="elm", next_check="2099-01-01T09:00:00+09:00")
        for bad in (task | {"destination": there}, task | {"destination": there, "worker": "lark", "user_messages": [word]}):
            self.assertTrue(self.call("elm", ("create_task", bad))[0].isError)
        self.assertTrue(self.call("elm", ("reply", {"chat": above, "messages": [word], "result": "answered", "text": "네", "destination": there}))[0].isError)
        self.assertTrue(self.call("lark", ("create_task", task | {"worker": "lark", "user_messages": [word], "destination": there}))[0].isError)
        made = self.ok("elm", "create_task", **task, user_messages=[word], destination=there)
        self.assertEqual((made["created"], made["task_chat"]), (True, there))
        self.ok("elm", "reply", chat=above, messages=[word], result="answered", text="갈래에서 정리할게요.", task=made["task"]["id"])
        self.assertEqual(client.get("/api/chats/" + there).json()["own"], [made["task"]["id"]])
        self.assertEqual(client.get("/api/chats/" + above).json()["own"], [])
        self.assertEqual(client.get("/" + made["task"]["id"]).status_code, 200)  # the older page still draws it


@unittest.skipUnless(sync_playwright, "playwright is not installed")
class Screens(Page):
    """A computer and a phone: nothing of the work shows in the conversation above but one line that leads to it."""

    def test_the_way_from_the_words_to_the_work_and_back(self):
        soon = datetime.now(timezone.utc) + timedelta(hours=3)
        above = self.c.start("elm", "지어낸 살림 이야기", title="살림")["id"]
        self.c.reply("elm", above, [self.c.read(above)["waiting"][-1]["id"]], "", "noted")
        self.c.say(above, "가계부를 따로 정리해 줘")
        word = self.c.read(above)["waiting"][-1]["id"]
        there = self.c.open("elm", "가계부", message=word)["id"]
        task = self.c.register("elm", [word], "가계부 정리", "g", "d", "elm", next_check=soon, destination=there)["task"]["id"]
        self.c.reply("elm", above, [word], "가계부 갈래에서 이어 갈게요.", "answered", task=task)
        self.c.propose("elm", task, "어느 달부터?", ["1월", "3월"], "", "이유")
        for width in (390, 1280):
            with self.subTest(width=width):
                context = self.browser.new_context(viewport={"width": width, "height": 850}, has_touch=width < 500, is_mobile=width < 500)
                page, errors = context.new_page(), []
                page.set_default_timeout(8000)
                page.on("pageerror", errors.append)

                page.goto(self.url + f"#chat/{above}")
                page.locator(f'[data-message="{word}"]').wait_for()
                marks = ("#strip", f"#own-{task}", ".decide")  # the line of work, the task beside the talk, its card
                self.assertEqual([page.locator(x).count() for x in marks], [0, 0, 0])
                self.assertNotIn("어느 달부터", page.locator(".scroll").inner_text())
                line = page.locator(".message", has_text="가계부를 따로").locator(".fate")
                self.assertEqual(line.count(), 1)
                line.click()
                page.wait_for_url(f"**#chat/{there}")
                page.locator(".decide", has_text="어느 달부터").wait_for()
                if width < 500:
                    page.locator("#strip").click()
                step = page.locator(".progress-steps > li", has=page.locator(f"#own-{task}"))
                self.assertIn("가계부 정리", step.locator("> details > summary").inner_text())  # its line says which to pick
                self.assertFalse(page.locator(f"#own-{task}").is_visible())
                step.locator("> details > summary").click()
                self.assertTrue(page.locator(f"#own-{task}").is_visible())
                there_has = marks if width < 500 else marks[1:]  # a wide screen has no line on top: the task is beside the talk
                self.assertTrue(all(page.locator(x).count() for x in there_has), there_has)  # they are there to be found

                page.goto(self.url + "#now")
                page.locator("a[href*='chat/']", has_text="가계부 정리").first.click()
                page.wait_for_url(f"**#chat/{there}/**")
                page.locator(".decide", has_text="어느 달부터").wait_for()

                page.goto(self.url + f"#task/{task}")
                page.locator(".head h1", has_text="가계부 정리").wait_for()
                page.get_by_text("처음 맡긴 말").or_(page.get_by_text("맡긴 내용")).first.click()
                page.get_by_role("link", name="원래 대화").first.click()
                page.wait_for_url(f"**#chat/{above}/{word}/{task}")
                page.locator(f'.message.target[data-message="{word}"]').wait_for()
                self.assertEqual(errors, [])
                context.close()


if __name__ == "__main__":
    unittest.main()
