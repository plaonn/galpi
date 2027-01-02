"""A task that was moved to another conversation of its assistant. All words and names are made up.

What the user says about it is asked about in every conversation it is or was in; a move grants nothing."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import random
import threading
import unittest

from store import Refused
from test_chat import ChatCase
from test_contracts import ASK, EXTERNAL, FINDING, METRICS, PLAN, PROOF, SUMMARY, attested, result


class MovedCase(ChatCase):
    def setUp(self):
        super().setUp()
        self.a = self.home["elm"]
        self.b, self.c_ = (self.c.start("elm", "자리", title=t)["id"] for t in ("둘째", "셋째"))
        self.task = self.take()["id"]

    def move(self, to, me="elm", task=None, **more):
        view = self.c.task(task or self.task)
        return self.c.shift(view["id"], to, view["chat"], view["turn"], view["chat_move"], me, **more)

    def inputs(self, task=None):
        with closing(self.s._connect()) as db:
            return {r[0] for r in db.execute("SELECT message FROM review_inputs WHERE task=?", (int((task or self.task)[2:]),))}

    def word(self, text, chat):
        return self.say(text, chat=chat)[1]

    def asked_by(self, task=None):
        return [e.get("asked_by") for e in self.c.task(task or self.task)["history"] if e["action"] == "대화 옮김"]


class Capture(MovedCase):
    def test_words_in_every_conversation_it_was_in_are_asked_about(self):
        never = self.word("아직 이 일이 온 적 없는 곳의 말", self.c_)
        self.move(self.b)
        in_a, in_b = self.word("처음 있던 곳의 말", self.a), self.word("지금 있는 곳의 말", self.b)
        self.assertEqual({in_a, in_b} & self.inputs(), {in_a, in_b})
        self.assertNotIn(never, self.inputs())
        self.move(self.c_)
        self.assertIn(never, self.inputs())  # what was already said there is asked about as it arrives
        named = self.word(f"{self.task}은 내가 볼게", self.a)
        later = self.word("지나온 곳의 말", self.b)
        self.move(self.a)
        self.assertEqual({named, later, self.word("돌아온 뒤", self.c_)} - self.inputs(), set())

    def test_the_number_written_in_words_on_other_work_still_reaches_it(self):
        other = self.take("다른 일 해 줘")["id"]
        self.move(self.b)
        self.c.say(self.a, f"그리고 {self.task}도 확인해", other)
        said = self.c.read(self.a)["waiting"][-1]["id"]
        self.assertIn(said, self.inputs())
        self.c.say(self.a, "이건 다른 일만", other)
        self.assertNotIn(self.c.read(self.a)["waiting"][-1]["id"], self.inputs())

    def test_arrival_leaves_out_what_was_put_on_other_work_and_what_came_before_it(self):
        early = self.word("일을 맡기기 전의 말", self.b)
        task = self.take("뒤에 맡긴 일")["id"]
        other = self.take("또 다른 일")["id"]
        self.move(self.b, task=other)
        self.c.say(self.b, "그 일에만 하는 말", other)
        chosen = self.c.read(self.b)["waiting"][-1]["id"]
        plain = self.word("누구 말인지 정하지 않은 말", self.b)
        self.c.say(self.b, f"{task}도 봐 줘", other)
        named = self.c.read(self.b)["waiting"][-1]["id"]
        self.move(self.b, task=task)
        got = self.inputs(task)
        self.assertEqual((plain in got, named in got, chosen in got, early in got), (True, True, False, False))

    def test_a_former_home_is_only_one_the_records_bear_out(self):
        self.move(self.b)
        forged = self.c.start("elm", "x", title="지어낸 곳")["id"]
        with closing(self.s._connect()) as db, db:
            row = dict(db.execute("SELECT * FROM task_moves").fetchone())
            row.pop("id")
            for change in (dict(was=int(forged[2:])), dict(chat=int(forged[2:])), dict(event=1)):
                bad = row | dict(was=int(forged[2:])) | change
                db.execute(f"INSERT INTO task_moves({','.join(bad)}) VALUES({','.join('?' * len(bad))})", tuple(bad.values()))
        self.assertNotIn(self.word("지어낸 자리의 말", forged), self.inputs())
        self.assertIn(self.word("실제로 있던 자리의 말", self.a), self.inputs())

    def test_another_assistant_taking_over_leaves_the_old_places_behind(self):
        self.move(self.b)
        self.c.act(self.task, 1, "move", to="lark")
        self.assertNotIn(self.word("전 담당의 대화에서 한 말", self.a), self.inputs())


class Request(MovedCase):
    def test_the_words_a_move_was_asked_with_are_kept_with_it_and_asked_about(self):
        elsewhere = self.c.start("elm", "x", title="상관없는 곳")["id"]
        said = self.word("그 작업 둘째 갈래로 옮겨", elsewhere)
        way = (self.task, self.b, self.a, 1, 0, "elm")
        self.assertTrue(self.c.shift(*way, user_message=said)["changed"])
        self.assertEqual(self.asked_by(), [{"actor": "user", "message": said, "chat": elsewhere}])
        self.assertIn(said, self.inputs())
        before = self.rows()
        self.assertFalse(self.c.shift(*way, user_message=said)["changed"])
        self.assertEqual(self.rows(), before)

    def test_without_it_nothing_is_made_up_and_the_screen_says_it_was_pressed(self):
        self.move(self.b)
        self.assertEqual(self.asked_by(), [None])
        self.move(self.a, me="user")
        self.assertEqual(self.asked_by(), [None, {"actor": "user", "screen": True}])
        said = self.word("옮겨 줘", self.a)
        self.refused("화면에서 옮길 때", self.move, self.b, me="user", user_message=said)

    def test_only_the_users_own_fresh_words_about_it_in_its_assistants_conversations(self):
        other = self.take("다른 일 해 줘")["id"]
        theirs = self.say("남의 비서에게 한 말", "lark")[1]
        self.c.reply("elm", self.a, [self.word("안녕", self.a)], "네", "answered")
        mine = self.c.show(self.a)["messages"][-1]["id"]
        q = self.c.contact("elm", "question", "날짜", "며칠?", self.task)["contact"]
        self.c.answer(q, "사흘")
        answered = self.c.read(self.a)["waiting"][-1]["id"]
        self.c.say(self.a, "이 일 옮겨", other)
        chosen = self.c.read(self.a)["waiting"][-1]["id"]
        named = self.word(f"{other} 옮겨", self.a)
        before = self.rows()
        for ident, why in ((theirs, "직접 남긴"), (mine, "직접 남긴"), (answered, "직접 남긴"), (999999, "직접 남긴"),
                           (1, "맡기 전"), (chosen, "다른 작업"), (named, "다른 작업")):
            with self.subTest(ident=ident):
                self.refused(why, self.move, self.b, user_message=ident)
        for bad in (True, "3", 0, -1):
            with self.assertRaises(Refused):
                self.move(self.b, user_message=bad)
        self.assertEqual(self.rows(), before)

    def test_words_already_used_or_from_before_the_last_move_are_stale(self):
        said = self.word("둘째로 옮겨", self.a)
        self.move(self.b, user_message=said)
        self.move(self.a, me="user")
        before = self.rows()
        self.refused("지난 이동 전", self.move, self.b, user_message=said)
        self.assertEqual(self.rows(), before)

    def test_at_once_it_is_moved_once_with_one_source(self):
        said = self.word("옮겨 줘", self.a)
        done = []

        def run(to):
            try:
                done.append(self.c.shift(self.task, to, self.a, 1, 0, "elm", user_message=said)["changed"])
            except Refused:
                done.append(None)
        threads = [threading.Thread(target=run, args=(to,)) for to in (self.b, self.c_) * 3]
        [t.start() for t in threads], [t.join() for t in threads]
        self.assertEqual((len(self.asked_by()), self.asked_by()[0]["message"]), (1, said))


class NoWiderGrant(MovedCase):
    def test_words_in_a_former_home_can_hold_but_never_release(self):
        self.move(self.b)
        release = f"{self.task} 검수하지 말고 끝나면 보고해"
        for chat in (self.a, self.b):
            said = self.word(release, chat)
            with self.subTest(chat=chat), self.assertRaises(Refused):
                self.c.record_review_term("elm", self.task, 1, "release", said, release, 0, len(release))
        hold = f"{self.task}은 내가 검수할게"
        said = self.word(hold, self.a)
        self.assertEqual(self.c.record_review_term("elm", self.task, 1, "hold", said, hold, 0, len(hold))["review_terms"]["state"], "held")


class ReportCase(MovedCase):
    """A task taken on to be reported, not reviewed: `delivery` (an answer here) or `external` (something looked into)."""

    def setUp(self):
        super().setUp()
        for chat in (self.b, self.c_):  # the words each place was opened with are answered, as a report asks of any place of its work
            self.c.reply("elm", chat, [self.c.read(chat)["waiting"][-1]["id"]], "네.", "answered")

    def taken(self, kind="delivery", **plan_changes):
        plan = (PLAN if kind == "delivery" else EXTERNAL) | plan_changes
        self.source = self.word(ASK, self.a)
        self.kind = kind
        task = self.c.reply("elm", self.a, [self.source], "확인할게요.", "taking", "설계 검토", "답 전달", self.at(5),
                            report_only=plan["review"] == "report", contract=dict(v=1, responsibility="take", plan=plan))["task"]["id"]
        if plan["review"] == "report":
            self.classify(task)
        self.task = task
        return task

    def ask_move(self, to, task=None):
        """The user asks for it where it is now; the assistant answers, moves it on those words and notes what they were."""
        task = task or self.task
        here = self.c.task(task)["chat"]
        said = self.word(f"{task} 옮겨 줘", here)
        self.c.reply("elm", here, [said], "옮길게요.", "answered")
        self.move(to, task=task, user_message=said)
        self.classify(task)
        return said

    def statement(self, task=None):
        task = task or self.task
        if self.kind == "delivery":
            return result(self.source), dict(summary=SUMMARY, evidence=PROOF)
        self.s.note("elm", task, "합성 표본을 대조", METRICS, FINDING)
        return attested(self.source, self.c.about(task)["work_contract"]["evidence_event"]), dict(summary=FINDING, evidence=METRICS)

    def report(self, statement=None, task=None, **changes):
        contract, what = statement or self.statement(task)
        return self.c.done(**(dict(me="elm", task=task or self.task, turn=1, outcome="completed", report_only=True, contract=contract) | what | changes))

    def held_back(self, words="", statement=None, task=None):
        statement = statement or self.statement(task)
        before = self.rows()
        with self.assertRaisesRegex(Refused, words):
            self.report(statement, task=task)
        self.assertEqual(self.rows(), before)
        self.assertEqual(self.s.get(task or self.task)["state"], "open")

    def reviewed(self, task=None):
        """However a report is refused, the result still goes to the user in the ordinary way."""
        contract, what = self.statement(task)
        contract.pop("attestation", None)
        out = self.c.done("elm", task or self.task, 1, "completed", contract=contract, **what)
        self.assertEqual((out["task"]["state"], out["task"]["holder"]), ("open", "user"))

    def forge(self, asked_by=None, to=None, row=True, event=True):
        """A move written beside the program, as nothing here does."""
        t = int(self.task[2:])
        with closing(self.s._connect()) as db, db:
            was, chat = db.execute("SELECT chat FROM tasks WHERE id=?", (t,)).fetchone()[0], int((to or self.b)[2:])
            gone, come = (db.execute("INSERT INTO messages(chat,sender,text,at,task) VALUES(?,'system','x',?,?)", (c, self.now, t)).lastrowid for c in (was, chat))
            ident = 1  # without an entry of its own: the row names some other one
            if event:
                data = {"from": f"H-{was}", "to": f"H-{chat}"} | ({"asked_by": asked_by} if asked_by else {})
                ident = db.execute("INSERT INTO events(ref,at,actor,action,turn,data) VALUES(?,?,'elm','대화 옮김',1,?)",
                                   (self.task, self.now, json.dumps(data))).lastrowid
            if row:
                db.execute("INSERT INTO task_moves(task,was,chat,gone,come,decision,event,actor,at) VALUES(?,?,?,?,?,0,?,'elm',?)",
                           (t, was, chat, gone, come, ident, self.now))
            db.execute("UPDATE tasks SET chat=? WHERE id=?", (chat, t))


KINDS = ("delivery", "external")


class NoContract(ReportCase):
    """Work from before contracts: told without review only on the user's own button."""

    def taken_back(self):
        """A result the user said they would judge, then taken back by its assistant: the screen offers a button."""
        self.task = self.take()["id"]
        hold = f"{self.task}은 내가 검수할게"
        said = self.word(hold, self.a)
        self.c.reply("elm", self.a, [said], "네.", "answered")
        self.c.record_review_term("elm", self.task, 1, "hold", said, hold, 0, len(hold))
        self.c.done("elm", self.task, 1, "completed", SUMMARY, PROOF)
        self.c.withdraw_request("elm", self.task, "다시 확인", 2, "확인", self.at(5))

    def press(self):
        offer = self.c.task(self.task)["report_consent"]
        self.c.consent_report(self.task, 3, "same", offer["basis"], offer["seen"])
        chat = self.c.task(self.task)["chat"]
        self.c.reply("elm", chat, [self.c.read(chat)["waiting"][-1]["id"]], "네.", "answered")

    def told(self):
        return self.c.done("elm", self.task, 3, "completed", SUMMARY, PROOF, report_only=True)["task"]["result"]

    def not_told(self, words):
        before = self.rows()
        self.refused(words, self.told)
        self.assertEqual(self.rows(), before)

    def test_a_button_pressed_before_the_move_is_not_used_after_it(self):
        self.taken_back()
        self.press()
        self.move(self.b, me="user")
        self.not_told("옮기기 전의 허용")

    def test_pressed_after_the_move_it_is_told_unless_something_was_said_since(self):
        self.taken_back()
        self.move(self.b, me="user")
        self.press()
        said = self.word("하나만 더", self.a)
        self.c.reply("elm", self.a, [said], "네.", "answered")
        self.not_told("허용 뒤의 말")

    def test_pressed_after_the_move_it_is_told(self):
        self.taken_back()
        self.move(self.b, me="user")
        self.press()
        self.assertEqual(self.told(), "completed")


class Reported(ReportCase):
    def each(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                self.setUp()
                yield self.taken(kind)

    def test_moved_on_the_users_words_or_button_it_is_reported_where_it_is(self):
        for name, ways in (("on", ("b",)), ("on and on", ("b", "c_")), ("and back", ("b", "c_", "a")), ("screen", ("screen",))):
            for task in self.each():
                with self.subTest(name):
                    for way in ways:
                        if way == "screen":
                            self.move(self.b, me="user")
                        else:
                            self.ask_move(getattr(self, way))
                    there = self.c.task(task)["chat"]
                    out = self.report()
                    self.assertEqual((out["task"]["result"], self.c.show(there)["messages"][-1]["id"]), ("completed", out["message"]))
                    self.assertTrue(self.report((result(self.source), dict(summary=SUMMARY, evidence=PROOF)) if self.kind == "delivery" else
                                                (attested(self.source, self.c.task(task)["history"][-1]["contract"]["attestation"]["evidence_event"]),
                                                 dict(summary=FINDING, evidence=METRICS)))["already_done"])

    def test_one_move_nobody_is_recorded_to_have_asked_for_leaves_it_to_review(self):
        for task in self.each():
            self.move(self.b)  # as every move made before this was recorded
            self.ask_move(self.c_)
            self.held_back("누가 옮기게 했는지")
            self.reviewed()

    def test_a_record_that_does_not_stand_one_to_one_leaves_it_to_review(self):
        cases = (("no entry", dict(event=False)), ("no row", dict(row=False)), ("nobody asked", {}),
                 ("not their words", dict(asked_by={"actor": "user", "message": 999, "chat": "H-1"})),
                 ("a button claimed", dict(asked_by={"actor": "user", "screen": True})))
        for name, how in cases:
            with self.subTest(name):
                self.setUp()
                self.taken()
                self.forge(**how)
                self.held_back("확인되지 않아|누가 옮기게")

    def test_the_line_starts_where_it_was_taken_on(self):
        self.taken()
        with closing(self.s._connect()) as db, db:  # its place was changed with no move written
            db.execute("UPDATE tasks SET chat=? WHERE id=?", (int(self.b[2:]), int(self.task[2:])))
        self.held_back()
        self.ask_move(self.c_)
        self.held_back("확인되지 않아")

    def test_what_the_assistant_planned_as_review_holds_nothing_after_a_move_either(self):
        for review in ("required", "unknown"):
            with self.subTest(review=review):
                self.setUp()
                self.taken(review=review)
                self.ask_move(self.b)
                self.assertEqual(self.report()["task"]["result"], "completed")

    def test_unanswered_words_about_it_in_any_place_it_was_hold_it(self):
        for task in self.each():
            self.ask_move(self.b)
            aside = self.word("그러고 보니 날씨 좋네", self.a)  # names no work and answers nothing of it
            said = self.word(f"{task}에 하나 더 물을게", self.a)
            self.held_back("남았습니다")
            self.c.reply("elm", self.a, [said], "답해요.", "answered")
            self.assertEqual(self.report()["task"]["result"], "completed")
            self.assertIn(aside, [m["id"] for m in self.c.read(self.a)["waiting"]])

    def test_words_in_a_former_place_are_listed_to_record_and_hold_nothing_by_themselves(self):
        for task in self.each():
            self.ask_move(self.b)
            said = self.word("그러고 보니 그건 어때", self.a)
            self.c.reply("elm", self.a, [said], "답해요.", "answered")  # an answer is not a classification
            self.assertIn(said, [x.get("source_message") for x in self.c.about(task)["review_terms"]["pending_inputs"]])
            self.assertEqual(self.report()["task"]["result"], "completed")

    def test_a_review_asked_for_in_a_former_place_holds_it(self):
        for task in self.each():
            self.ask_move(self.b)
            hold = f"{task}은 내가 검수할게"
            said = self.word(hold, self.a)
            self.c.reply("elm", self.a, [said], "알겠어요.", "answered")
            self.c.record_review_term("elm", task, 1, "hold", said, hold, 0, len(hold))
            self.held_back("검수")

    def test_words_from_before_that_were_never_recorded_hold_it_only_while_they_wait_about_it(self):
        for task in self.each():
            self.ask_move(self.b)
            with closing(self.s._connect()) as db, db:  # as an earlier program left them: said in a former place, never routed
                put = lambda text, handled: db.execute(
                    "INSERT INTO messages(chat,sender,text,at,handled_at,how) VALUES(?,'user',?,?,?,?)",
                    (int(self.a[2:]), text, self.now, handled, handled and "answered")).lastrowid
                put("예전 말", self.now)
                waiting = put(f"{task} 예전에 남긴 말", None)
            self.held_back("남았습니다")
            self.c.reply("elm", self.a, [waiting], "답해요.", "answered")
            self.assertEqual(self.report()["task"]["result"], "completed")

    def test_what_was_checked_before_a_move_is_told_after_it(self):
        self.taken("external")
        noted = self.statement()
        self.ask_move(self.b)
        said = self.word("덧붙여 둘게", self.a)
        self.c.reply("elm", self.a, [said], "네.", "answered")
        self.assertEqual(self.report(noted)["task"]["result"], "completed")

    def test_an_earlier_consent_is_not_used_after_a_move(self):
        task = self.taken()
        hold = f"{task}은 내가 검수할게"
        said = self.word(hold, self.a)
        self.c.reply("elm", self.a, [said], "네.", "answered")
        self.c.record_review_term("elm", task, 1, "hold", said, hold, 0, len(hold))
        contract, what = self.statement()
        self.c.done("elm", task, 1, "completed", contract=contract, **what)
        self.c.withdraw_request("elm", task, "다시 확인", 2, "확인", self.at(5))
        offer = self.c.task(task)["report_consent"]
        self.c.consent_report(task, 3, "same", offer["basis"], offer["seen"])
        grant = self.c.task(task)["report_consent"]
        self.assertTrue(grant["granted"])
        said = self.c.read(self.a)["waiting"][-1]["id"]
        self.c.reply("elm", self.a, [said], "네.", "answered")
        self.move(self.b, me="user")
        before = self.rows()
        with self.assertRaisesRegex(Refused, "보고 동의"):
            self.report((contract | dict(consent=grant["granted"]["id"], prior_event=self.c.task(task)["history"][-1].get("event", 1)), what), turn=3)
        self.assertEqual(self.rows(), before)

    def test_work_that_changed_hands_and_came_back_is_reviewed(self):
        task = self.taken()
        self.ask_move(self.b)
        self.s.reassign("elm", task, "lark", "잠시", "넘김")
        self.s.reassign("lark", task, "elm", "다시", "돌려줌")
        self.s.ack("elm", task, 3, self.at(5))
        self.assertEqual(self.s.get(task)["state"], "open")
        before = self.rows()
        with self.assertRaises(Refused):
            self.report(turn=3)
        self.assertEqual(self.rows(), before)

    def test_work_below_it_and_other_work_are_as_if_it_had_stayed(self):
        task = self.taken()
        child = self.s.create_task("elm", "분석", "g", "d", "lark", parent=task)["task"]["id"]
        self.ask_move(self.b)
        self.held_back("하위 작업")
        self.s.done("lark", child, 1, "completed", "분석")
        other = self.take("다른 일 해 줘")["id"]
        self.c.say(self.a, "이건 그 일 얘기", other)
        said = self.c.read(self.a)["waiting"][-1]["id"]
        self.c.reply("elm", self.a, [said], "네.", "answered", task=other)
        self.assertNotIn(said, self.inputs(task))  # put on the other work by the user: not asked about here
        self.assertEqual(self.report()["task"]["result"], "completed")

    def test_at_once_it_is_told_once(self):
        self.taken()
        self.ask_move(self.b)
        statement = self.statement()
        with ThreadPoolExecutor(4) as pool:
            out = list(pool.map(lambda _: self.report(statement), range(4)))
        self.assertEqual((len({x["message"] for x in out}), sum(bool(x.get("already_done")) for x in out), self.actions(self.task).count("끝냄")), (1, 3, 1))


class Held(ReportCase):
    """A request left unanswered where it was made, after its work moved on."""

    def registered(self, title="설계 검토", chat=None, source=None, review="unknown"):
        if source is None:
            source = self.word(ASK, chat or self.a)
        task = self.c.register("elm", [source], title, "목표", "기준", "elm", next_check=self.at(5),
                               contract=PLAN | {"review": review})["task"]["id"]
        return task, source

    def hold(self, chat, words, task, turn=1):
        return self.c.reply("elm", chat, words, "맡고 있어요.", "answered", task=task,
                            contract=dict(v=1, responsibility="held", turn=turn))

    def not_held(self, *args, **more):
        before = self.rows()
        with self.assertRaises(Refused):
            self.hold(*args, **more)
        self.assertEqual(self.rows(), before)

    def test_the_very_request_is_answered_where_it_was_made(self):
        for ways in (("b",), ("b", "c_")):
            with self.subTest(ways):
                self.setUp()
                task, source = self.registered()
                for way in ways:
                    self.move(getattr(self, way), task=task)
                out = self.hold(self.a, [source], task)
                self.assertEqual((out["chat"], self.c.task(task)["chat"]), (self.a, getattr(self, ways[-1])))
                self.assertFalse(self.c.read(self.a)["waiting"])
                self.assertEqual(self.s.get(task)["state"], "open")  # nothing is submitted or reviewed by it

    def test_only_those_words_there_in_the_present_turn_and_hands(self):
        task, source = self.registered()
        self.move(self.b, task=task)
        later = self.word("나중에 덧붙인 말", self.a)
        self.not_held(self.a, [later], task)
        self.not_held(self.a, [source, later], task)
        self.move(self.c_, task=task)
        self.not_held(self.b, [self.word("지나온 곳의 말", self.b)], task)
        self.not_held(self.a, [source], task, turn=2)
        elsewhere = self.c.start("elm", "x", title="다른 시작")["id"]
        self.c.reply("elm", elsewhere, [self.c.read(elsewhere)["waiting"][-1]["id"]], "네.", "answered")
        other, _ = self.registered("딴 데서 맡은 일", chat=elsewhere)
        self.move(self.b, task=other)
        self.not_held(self.a, [source], other)

    def test_a_line_that_is_not_borne_out_answers_nothing_elsewhere(self):
        task, source = self.registered()
        self.task = task
        self.forge(row=False)
        self.not_held(self.a, [source], task)

    def test_the_request_answered_after_a_move_leaves_the_task_reportable_as_before(self):
        source = self.word(ASK, self.a)
        task = self.c.register("elm", [source], "설계 검토", "목표", "기준", "elm", next_check=self.at(5),
                               report_only=True, contract=PLAN | {"review": "report"})["task"]["id"]
        self.task, self.source, self.kind = task, source, "delivery"
        self.classify(task)
        self.ask_move(self.b)
        self.held_back("미답")
        self.hold(self.a, [source], task)
        self.classify(task)
        self.assertEqual(self.report()["task"]["state"], "closed")

    def follow(self, task, source, next_one):
        if any(m["id"] == source for m in self.c.read(self.a)["waiting"]):
            self.hold(self.a, [source], task)
        return self.c.done("elm", task, 1, "completed", SUMMARY, PROOF, contract=result(source, follow_up=next_one, follow_turn=1))

    def test_a_follow_up_taken_on_in_the_same_place_may_have_moved_apart(self):
        for moved in ("first", "follow-up", "both"):
            with self.subTest(moved):
                self.setUp()
                task, source = self.registered()
                next_one, _ = self.registered("후속 확인", source=source)
                if moved != "follow-up":
                    self.move(self.b, task=task)
                if moved != "first":
                    self.move(self.c_, task=next_one)
                out = self.follow(task, source, next_one)["task"]
                self.assertEqual((out["holder"], out["state"]), ("user", "open"))  # the ordinary review, as ever
                self.c.act(task, out["turn"], "accept")
                self.assertEqual(self.s.get(task)["state"], "closed")

    def test_no_follow_up_from_another_place_or_over_a_line_not_borne_out(self):
        task, source = self.registered()
        elsewhere = self.c.start("elm", "x", title="다른 시작")["id"]
        self.c.reply("elm", elsewhere, [self.c.read(elsewhere)["waiting"][-1]["id"]], "네.", "answered")
        other, _ = self.registered("딴 데서 맡은 일", chat=elsewhere)
        self.hold(self.a, [source], task)
        self.move(self.b, task=task)
        before = self.rows()
        with self.assertRaisesRegex(Refused, "차례"):
            self.follow(task, source, other)
        self.assertEqual(self.rows(), before)
        next_one, _ = self.registered("후속 확인", source=source)
        self.task = next_one
        self.forge(to=self.c_, event=False)
        before = self.rows()
        with self.assertRaisesRegex(Refused, "차례"):
            self.follow(task, source, next_one)
        self.assertEqual(self.rows(), before)


class Buttons(ReportCase):
    """What the program writes as the user's after a button stays the program's, wherever a task moves."""

    def pressed(self, task, chat, title="순서"):
        self.c.propose("elm", task, title, ["가", "나"], "", "둘 다 됨")
        with closing(self.s._connect()) as db:
            decision = db.execute("SELECT MAX(id) FROM decisions").fetchone()[0]
        self.c.decide(f"D-{decision}", "가")
        note = self.c.read(chat)["waiting"][-1]["id"]
        self.c.reply("elm", chat, [note], "네.", "answered")
        return note

    def mark(self, note):
        """What the program still knows the message as, and the tasks asked about it."""
        with closing(self.s._connect()) as db:
            m = db.execute("SELECT * FROM messages WHERE id=?", (note,)).fetchone()
            return self.c._written(db, m), [r[0] for r in db.execute("SELECT task FROM review_inputs WHERE message=?", (note,))]

    def test_its_own_notice_is_no_word_of_the_user_after_it_moved_away_and_back(self):
        task = self.taken()
        note = self.pressed(task, self.a)
        for chat in (self.b, self.a):
            self.move(chat, me="user")
        self.assertEqual(self.mark(note), ("decided", []))
        self.assertTrue(next(m for m in self.c.show(self.a)["messages"] if m["id"] == note)["auto"])
        with self.assertRaisesRegex(Refused, "직접 쓴 메시지"):
            self.c.say(self.a, "이 알림에 답장", reply_to=note)

    def test_no_kind_of_notice_is_asked_about_when_a_task_arrives_where_it_is(self):
        first = self.taken()
        other = self.take("다른 일 해 줘")["id"]
        notes = {"decided": self.pressed(other, self.a, f"{first} 순서")}  # named, so the number brings it to the other task too
        third = self.c.reply("elm", self.a, [self.word("다음 일 해 줘", self.a)], "맡을게요.", "taking", f"{first} 다음 일", "끝", self.at(5))["task"]["id"]
        self.c.act(third, 1, "stop")
        notes["stopped"] = self.c.read(self.a)["waiting"][-1]["id"]
        self.c.reply("elm", self.a, [notes["stopped"]], "네.", "answered")
        self.withdrawn_for_report(first)
        offer = self.c.task(first)["report_consent"]
        self.c.consent_report(first, 3, "same", offer["basis"], offer["seen"])
        notes["consent"] = self.c.read(self.a)["waiting"][-1]["id"]
        self.c.reply("elm", self.a, [notes["consent"]], "네.", "answered")
        for chat in (self.b, self.a):
            self.move(chat, task=first, me="user")
        for kind, note in notes.items():
            with self.subTest(kind):
                self.assertEqual(self.mark(note), (kind, []))

    def naming_both(self, x, chat):
        """Another task's notice, in `chat`, whose decision title the assistant wrote with both numbers."""
        y = self.taken()
        if chat != self.a:
            self.move(chat, task=y, me="user")
        return y, self.pressed(y, chat, f"{x} {y} 순서")

    def refused_as_the_words_of_a_move(self, y, note, to):
        before = self.rows()
        with self.assertRaisesRegex(Refused, "직접 남긴 말"):
            self.move(to, task=y, user_message=note)
        self.assertEqual(self.rows(), before)

    def test_a_notice_naming_an_arriving_task_is_still_none_of_the_users_words(self):
        x = self.take()["id"]
        y, note = self.naming_both(x, self.b)
        self.move(self.b, task=x, me="user")
        self.assertEqual(self.mark(note), ("decided", []))
        self.refused_as_the_words_of_a_move(y, note, self.a)

    def test_nor_does_it_become_the_source_of_a_move_after_a_round_trip(self):
        x = self.take()["id"]
        y, note = self.naming_both(x, self.a)
        for chat in (self.b, self.a):
            self.move(chat, task=x, me="user")
        self.assertEqual(self.mark(note), ("decided", []))
        self.refused_as_the_words_of_a_move(y, note, self.b)

    def withdrawn_for_report(self, task):
        """Handed in for review because of the user's words, then taken back by the assistant: where a consent button is offered."""
        hold = f"{task}은 내가 검수할게"
        said = self.word(hold, self.c.task(task)["chat"])
        self.c.reply("elm", self.c.task(task)["chat"], [said], "네.", "answered")
        self.c.record_review_term("elm", task, 1, "hold", said, hold, 0, len(hold))
        contract, what = self.statement(task)
        self.c.done("elm", task, 1, "completed", contract=contract, **what)
        self.c.withdraw_request("elm", task, "다시 확인", 2, "확인", self.at(5))
        return contract, what

    def test_a_consent_from_before_scopes_is_not_used_after_a_move_either(self):
        for follow in (True, False):
            for moved in (False, True):
                with self.subTest(follow=follow, moved=moved):
                    self.setUp()
                    task = self.taken()
                    contract, what = self.withdrawn_for_report(task)
                    with closing(self.s._connect()) as db, db:  # what an earlier version wrote for its button: no basis, no message
                        seen = db.execute("SELECT MAX(id) FROM messages").fetchone()[0]
                        self.s._log(db, self.now, "user", task, "보고 허용", 3, seen=seen, **({"follow": True} if follow else {}))
                        grant = db.execute("SELECT MAX(id) FROM events").fetchone()[0]
                        prior = self.c._since_review(db, db.execute("SELECT * FROM tasks WHERE id=?", (int(task[2:]),)).fetchone())[0]["event"]
                    used = (contract | dict(consent=grant, prior_event=prior), what)
                    if moved:
                        self.move(self.b, me="user")
                        before = self.rows()
                        with self.assertRaisesRegex(Refused, "앞선 보고 동의|옮기기 전의 허용"):
                            self.report(used, turn=3)
                        self.assertEqual(self.rows(), before)
                    else:  # the same grant closes it where it stayed, so only the move is what refuses it above
                        self.assertEqual(self.report(used, turn=3)["task"]["result"], "completed")


def program(seed):
    """Deterministic: what is said, answered, classified, noted and moved. Places are letters: the task is taken on in `a`, may be
    moved between a, b and c, and is never in d. Words are named by their order, which is the same in both runs. Everything is first
    dealt with as it should be; then most programs leave out one such step, so that each obligation is missed on its own."""
    rng = random.Random(seed)
    steps, said, here = [], 0, "a"
    for _ in range(rng.randint(2, 6)):
        kind = rng.choice(("say", "say", "say", "move", "move", "note", "other"))
        if kind == "move":
            to = rng.choice([x for x in "abc" if x != here])
            how = rng.choice(("asked",) * 8 + ("screen", "screen", "unasked"))
            steps.append(("move", here, to, how, said))
            if how == "asked":
                steps.append(("classify", said, "no_effect"))
                said += 1
            here = to
        elif kind == "note":
            steps.append(("note",))
        else:
            words = rng.choice(("plain", "plain", "named", "hold")) if kind == "say" else "other"
            steps += [("say", rng.choice("abcd"), words), ("answer", said),
                      ("classify", said, "hold" if words == "hold" and rng.random() < .5 else "no_effect")]
            said += 1
    steps.append(("note",))
    left_out = rng.choice((None, "answer", "classify", "note"))
    found = [i for i, x in enumerate(steps) if x[0] == left_out]
    if found:
        del steps[found[-1] if left_out == "note" else rng.choice(found)]
    return steps


class Property(ReportCase):
    def play(self, steps, kind, moved):
        self.setUp()
        d = self.c.start("elm", "자리", title="넷째")["id"]
        self.c.reply("elm", d, [self.c.read(d)["waiting"][-1]["id"]], "네.", "answered")
        task = self.taken(kind)
        other = self.take("다른 일 해 줘")["id"]
        self.classify(task)
        place = {"a": self.a, "b": self.b, "c": self.c_, "d": d}
        homes = {"a"} | {s[2] for s in steps if s[0] == "move"}  # in the run that never moves, all of these are the one place
        where = lambda x: place[x] if moved or x not in homes else self.a
        said = []  # (chat, message)
        due = []  # (message, term) still to be recorded

        def classify(index, term):
            due.append((said[index][1], term))

        def settle():
            """Only a recorded hold keeps a result, and words said where the work had not been yet can be recorded only once it is there."""
            for mid, term in list(due):
                if any(x.get("source_message") == mid for x in self.c.about(task)["review_terms"]["pending_inputs"]):
                    self.classify(task, term, message=mid)
                    due.remove((mid, term))

        for step in steps:
            if step[0] == "say":
                _, x, words = step
                text = {"plain": "그건 어떻게 됐어", "named": f"{task} 얘기인데", "hold": f"{task}은 내가 검수할게", "other": f"{other} 얘기야"}[words]
                self.c.say(where(x), text)
                said.append((where(x), self.c.read(where(x))["waiting"][-1]["id"]))
            elif step[0] == "answer":
                chat, mid = said[step[1]]
                self.c.reply("elm", chat, [mid], "네.", "answered")
            elif step[0] == "classify":
                classify(step[1], step[2])
            elif step[0] == "note":
                self.s.note("elm", task, "합성 표본을 대조", METRICS, FINDING)
            else:
                _, here, to, how, _ = step
                if how == "asked":
                    chat = where(here)
                    mid = self.word(f"{task} 옮겨 줘", chat)
                    self.c.reply("elm", chat, [mid], "옮길게요.", "answered")
                    said.append((chat, mid))
                if moved:
                    self.move(place[to], me="user" if how == "screen" else "elm", task=task,
                              **({"user_message": said[-1][1]} if how == "asked" else {}))
            settle()
        if kind == "delivery":
            statement = result(self.source), dict(summary=SUMMARY, evidence=PROOF)
        else:
            event = self.c.about(task)["work_contract"].get("evidence_event") or 1
            statement = attested(self.source, event), dict(summary=FINDING, evidence=METRICS)
        try:
            self.report(statement, task=task)
            return True
        except Refused:
            return False

    def test_no_moved_task_is_reported_unless_it_would_have_been_had_it_stayed(self):
        seen = {}
        for seed in range(400):
            steps = program(seed)
            if not any(s[0] == "move" for s in steps):
                continue
            kind = KINDS[seed % 2]
            with self.subTest(seed=seed, kind=kind):
                got = self.play(steps, kind, moved=True), self.play(steps, kind, moved=False)
                self.assertNotEqual(got, (True, False), steps)
                seen.setdefault((kind, got), []).append(seed)
        for kind in KINDS:  # not vacuous: some moved reports do go through, and some are held only because of the move
            self.assertGreaterEqual(len(seen.get((kind, (True, True)), ())), 5, {k: len(v) for k, v in seen.items()})
            self.assertTrue(seen.get((kind, (False, True))), {k: len(v) for k, v in seen.items()})
            self.assertTrue(seen.get((kind, (False, False))), {k: len(v) for k, v in seen.items()})


if __name__ == "__main__":
    unittest.main()
