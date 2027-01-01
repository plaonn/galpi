"""A work contract for work put into a branch (`destination`). All words and names are made up.

The words stay where they were said and the task lives in the branch. Both are watched; only the validated source counts."""

from contextlib import closing
from datetime import datetime, timedelta, timezone
import unittest

from chat import Chats
from store import Refused, USER
from test_contracts import EXTERNAL, FINDING, METRICS, NONE, PILOT, PLAN, attested, result
from test_place import Placing
import test_server
import test_ui

HELD = dict(v=1, responsibility="held", turn=1)
ROUTES = ("reply", "register")
KINDS = ("delivery", "objective", "legacy")
PLANS = {"delivery": PLAN, "objective": EXTERNAL, "legacy": None}
PLAIN = "표를 정리했어요"


class PlacedCase(Placing):
    def take(self, kind="objective", route="reply", words=None, destination=None, **plan_changes):
        plan = PLANS[kind] and PLANS[kind] | plan_changes
        words = words or [self.word]
        report = not plan or plan["review"] == "report"
        if route == "reply":
            out = self.c.reply("elm", self.above, words, "갈래에서 확인할게요.", "taking", "첫 후보", "결과 보고", self.at(5),
                               report_only=report, destination=self.there if destination is None else destination,
                               contract=plan and dict(v=1, responsibility="take", plan=plan))
            self.classify(out["task"]["id"])
            return out["task"]["id"]
        task = self.register(words, destination, report_only=report, contract=plan)["task"]["id"]
        self.c.reply("elm", self.above, words, "갈래에서 확인할게요.", "answered", task=task, contract=plan and HELD)
        self.classify(task)
        return task

    def statement(self, task, kind, words=None):
        """A final note where one is needed, then what `done` is to carry."""
        words = words or [self.word]
        if kind == "legacy":
            return self.late(task)
        if kind == "delivery":
            return result(*words)
        self.s.note("elm", task, "합성 표본을 대조", METRICS, FINDING)
        return attested(words[0], self.c.about(task)["work_contract"]["evidence_event"]) | dict(sources=words)

    def report(self, task, statement, **changes):
        return self.c.done(**(dict(me="elm", task=task, turn=1, outcome="completed", summary=FINDING if statement and not statement.get("late") else PLAIN, evidence=METRICS,
                                   report_only=True, contract=statement) | changes))

    def move(self, task, to):
        about = self.c.about(task)
        moved = self.c.shift(task, to, about["chat"], self.s.get(task)["turn"], about["chat_move"], "elm")
        self.assertEqual((moved["changed"], self.chat_of(task)), (True, to))

    def held_back(self, task, statement, **changes):
        before = self.rows()
        with self.assertRaises(Refused):
            self.report(task, statement, **changes)
        self.assertEqual(self.rows(), before)
        self.assertEqual(self.s.get(task)["state"], "open")

    def nothing_written(self, call, *args, **more):
        before = self.rows()
        with self.assertRaises(Refused):
            call(*args, **more)
        self.assertEqual(self.rows(), before)


class Bound(PlacedCase):
    def test_each_route_binds_the_words_and_the_branch_and_reports_there(self):
        for route in ROUTES:
            for kind in KINDS:  # also the control for every refusal below: with nothing in the way, it is told
                with self.subTest(route=route, kind=kind):
                    self.setUp()
                    task = self.take(kind, route)
                    if kind != "legacy":
                        contract = self.c.about(task)["work_contract"]
                        self.assertEqual((contract["origin"], f"H-{contract['chat']}", contract["sources"]),
                                         ({"chat": int(self.above[2:]), "messages": [self.word]}, self.there, [self.word]))
                    above = self.c.show(self.above)["messages"]
                    out = self.report(task, self.statement(task, kind))
                    self.assertEqual(out["task"]["result"], "completed")
                    told = self.c.show(self.there)["messages"][-1]
                    self.assertEqual((told["id"], told["text"]), (out["message"], PLAIN if kind == "legacy" else FINDING))
                    self.assertNotIn("reply_to", told)  # nothing of the other conversation is carried over
                    self.assertEqual(len(self.c.show(self.above)["messages"]), len(above))
                    end = self.c.task(task)["history"][-1]
                    self.assertNotIn("authorization", end)
                    self.assertEqual((end["actor"], self.s.get(task)["result"]), ("elm", "completed"))

    def test_without_a_destination_the_receipts_are_what_they_were(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                self.setUp()
                task = self.take(kind, destination="")
                self.assertNotIn("origin", (self.c.about(task).get("work_contract") or {}))
                self.assertEqual((self.table("placed"), self.chat_of(task)), ([], self.above))
                self.assertEqual(self.report(task, self.statement(task, kind))["task"]["result"], "completed")

    def test_words_in_both_conversations_bind_only_the_ones_said_elsewhere(self):
        here = self.ask(self.there, "표도 넣어 줘")
        task = self.register([self.word, here], report_only=True, contract=PLAN)["task"]["id"]
        self.assertEqual(self.c.about(task)["work_contract"]["origin"]["messages"], [self.word])
        self.c.reply("elm", self.above, [self.word], "네", "answered", task=task, contract=HELD)
        self.c.reply("elm", self.there, [here], "네", "answered", task=task, contract=HELD)
        self.classify(task)
        self.assertEqual(self.report(task, result(self.word, here))["task"]["result"], "completed")

    def test_words_of_two_conversations_without_a_destination_are_still_refused(self):
        here = self.ask(self.there, "표도 넣어 줘")
        self.nothing_written(self.register, [self.word, here], "", report_only=True, contract=PLAN)


class Mapping(PlacedCase):
    def test_only_a_branch_that_started_from_the_words_takes_the_contract(self):
        other = self.ask(self.above, "다른 일")
        self.c.reply("elm", self.above, [other], "네", "noted")
        sibling = self.branch(other, "형제")
        inside = self.ask(self.there, "갈래 안의 말")
        self.c.reply("elm", self.there, [inside], "네", "noted")
        nested = self.branch(inside, "하위")
        empty = self.c.open("elm", "시작한 말 없음")["id"]
        theirs = self.c.open("lark", "남의 갈래")["id"]
        put_away = self.branch(self.word, "보관")
        self.refused("사용자만", self.c.change, "elm", put_away, archived=True)
        self.historical_assistant_archive(put_away)
        base = self.home["elm"]
        for destination in (sibling, nested, empty, theirs, put_away, base):
            for route in ROUTES:
                for kind in ("delivery", "objective"):
                    with self.subTest(destination=destination, route=route, kind=kind):
                        self.nothing_written(self.take, kind, route, destination=destination)

    def test_a_moved_branch_keeps_the_binding_and_a_moved_task_needs_review(self):
        elsewhere = self.c.open("elm", "다른 곳")["id"]
        task = self.take("delivery")
        statement = result(self.word)
        self.move(task, elsewhere)
        self.assertEqual(self.c.about(task)["work_contract"]["origin"]["chat"], int(self.above[2:]))
        self.held_back(task, statement)
        self.move(task, self.there)
        self.held_back(task, statement)
        self.c.done("elm", task, 1, "completed", FINDING, METRICS, contract=statement)
        self.assertEqual(self.s.get(task)["holder"], USER)

    def test_branches_moved_about_keep_the_one_binding(self):
        elsewhere = self.c.start("elm", "딴 이야기", title="딴 곳")["id"]
        late = self.ask(elsewhere, "여기 아래로 올 갈래가 있어")
        self.c.reply("elm", elsewhere, [late], "네", "noted")
        self.c.move(self.there, elsewhere, self.above, 0)
        line = self.c.show(elsewhere)["messages"][-1]["id"]
        self.c.move(self.above, elsewhere, self.home["elm"], 0)
        for words in ([late], [line]):  # where it hangs now, and the line a move left, ask for nothing
            self.nothing_written(self.register, words, report_only=True, contract=PLAN)
        task = self.take("objective")
        self.assertEqual(self.c.about(task)["work_contract"]["origin"], {"chat": int(self.above[2:]), "messages": [self.word]})
        statement = self.statement(task, "objective")
        self.ask(elsewhere, "새 부모에서 한 다른 말")  # the new parent is neither where it was asked nor where the work is
        self.assertEqual(self.report(task, statement)["task"]["result"], "completed")

    def test_where_it_was_asked_being_put_away_changes_no_binding(self):
        task = self.take("delivery")
        for who in ("elm", USER):  # older assistant archive and a current user archive
            with self.subTest(who=who):
                if who == "elm":
                    self.refused("사용자만", self.c.change, who, self.above, archived=True)
                    self.historical_assistant_archive(self.above)
                else:
                    self.c.change(USER, self.above, archived=True)
                self.nothing_written(self.c.say, self.above, "보관한 곳의 말")
                self.assertEqual(self.c.about(task)["work_contract"]["origin"]["chat"], int(self.above[2:]))
                self.assertEqual(self.chat_of(task), self.there)
                self.c.change(USER, self.above, archived=False)
        self.ask(self.above, "다시 열고 한 말")
        self.held_back(task, result(self.word))

    def test_another_assistant_an_older_message_and_a_second_copy_get_nothing(self):
        older = self.table("messages", "chat=? AND sender=?", int(self.above[2:]), USER)[0]["id"]
        self.assertNotEqual(older, self.word)
        for words in ([older], [older, self.word]):
            self.nothing_written(self.register, words, report_only=True, contract=PLAN)
        self.nothing_written(self.register, me="lark", report_only=True, contract=PLAN)
        task = self.register(report_only=True, contract=EXTERNAL)["task"]["id"]
        before = self.rows()
        again = self.register(report_only=True, contract=EXTERNAL)
        self.assertEqual((again["created"], again["task"]["id"], self.rows()), (False, task, before))
        self.nothing_written(self.register, report_only=True, contract=EXTERNAL | dict(objective="research"))
        self.nothing_written(self.register, goal="다른 목적", report_only=True, contract=PLAN)
        # Neither an unrelated message there nor another conversation may hold the task.
        unrelated = self.ask(self.above, "전혀 다른 말")
        for words in ([unrelated], [unrelated, self.word]):
            self.nothing_written(self.c.reply, "elm", self.above, words, "네", "answered", task=task, contract=HELD)
        side = self.c.open("elm", "옆")["id"]
        aside = self.ask(side, "옆의 말")
        self.nothing_written(self.c.reply, "elm", side, [aside], "네", "answered", task=task, contract=HELD)
        self.nothing_written(self.c.reply, "lark", self.above, [self.word], "네", "answered", task=task, contract=HELD)
        self.c.reply("elm", self.above, [unrelated], "네", "answered", contract=NONE)
        self.c.reply("elm", self.above, [self.word], "네", "answered", task=task, contract=HELD)
        statement = self.statement(task, "objective")
        for change in (dict(me="lark"), dict(turn=2), dict(evidence=METRICS[::-1]), dict(summary="다름")):
            self.held_back(task, statement, **change)
        for wrong in (statement | dict(sources=[older]), statement | dict(sources=[self.word, unrelated]),
                      statement | dict(attestation=statement["attestation"] | dict(evidence_event=statement["attestation"]["evidence_event"] - 1))):
            self.held_back(task, wrong)

    def test_objective_registration_requires_bound_reply_before_evidence_and_worker_role(self):
        task = self.register(report_only=True, contract=EXTERNAL)["task"]["id"]
        self.s.note("elm", task, "답장 전 측정", METRICS, FINDING)
        early = attested(self.word, self.c.about(task)["work_contract"]["evidence_event"])
        self.held_back(task, early)
        self.c.reply("elm", self.above, [self.word], "갈래에서 측정할게요.", "answered", task=task, contract=HELD)
        self.held_back(task, early)  # evidence recorded before the bound reply never qualifies
        fresh = self.statement(task, "objective")
        self.c.done("elm", task, 1, "completed", FINDING, METRICS, contract=result(self.word, scope="external"))
        self.assertEqual(self.s.get(task)["role"], "reviewer")
        self.held_back(task, fresh, turn=2)

    def test_followup_must_be_in_the_same_branch_and_never_in_the_source(self):
        task = self.take("delivery", "register")
        in_branch = self.register(title="같은 갈래 후속", contract=PLAN | dict(review="required"))["task"]["id"]
        in_source = self.register(destination="", title="원래 대화 후속", contract=PLAN | dict(review="required"))["task"]["id"]
        self.nothing_written(self.c.done, "elm", task, 1, "completed", FINDING, METRICS,
                             contract=result(self.word, follow_up=in_source, follow_turn=1))
        self.held_back(task, result(self.word, follow_up=in_branch, follow_turn=1))
        self.c.done("elm", task, 1, "completed", FINDING, METRICS,
                    contract=result(self.word, follow_up=in_branch, follow_turn=1))
        self.assertEqual(self.s.get(task)["holder"], USER)

    def test_a_finished_one_is_returned_only_for_the_very_same_contract(self):
        task = self.take("delivery", "register")
        self.report(task, result(self.word))
        before = self.rows()
        again = self.register(report_only=True, contract=PLAN)
        self.assertEqual((again["created"], again["task"]["id"], self.rows()), (False, task, before))
        self.nothing_written(self.register, report_only=True, contract=PLAN | dict(outside="excluded"))

    def test_a_warning_is_not_settled_from_a_branch(self):
        self.c.reply("elm", self.above, [self.word], "곧 알려드릴게요.", "answered", contract=dict(v=1, responsibility="deliver"))
        warned = self.c.show(self.above)["messages"][-1]["id"]
        self.nothing_written(self.register, report_only=True, contract=PLAN | dict(warning=warned))


class Histories(PlacedCase):
    def rows_but_placed(self):
        return [line for line in self.rows() if "placed" not in line]

    def test_a_file_from_before_is_opened_without_rewriting_or_closing_anything(self):
        def fresh_chat(name):
            chat = self.c.start("elm", f"{name} 시작", title=name)["id"]
            self.c.reply("elm", chat, [self.c.read(chat)["waiting"][-1]["id"]], "네", "noted")
            return chat

        # basic (legacy 보고 허용), scoped (scoped 보고 동의 / 거절), typed (typed delivery + v1 warning), typed objective
        records = []
        legacy_chat = fresh_chat("옛 허용")
        legacy_message = self.ask(legacy_chat, "basic 일")
        legacy_task = self.c.reply("elm", legacy_chat, [legacy_message], "맡을게요", "taking", "basic 일", "완료", self.at(5))["task"]["id"]
        self.c.done("elm", legacy_task, 1, "completed", PLAIN, METRICS)
        self.c.withdraw_request("elm", legacy_task, "확인", 2, "확인", self.at(6))
        with closing(self.s._connect()) as db:
            seen = db.execute("SELECT COALESCE(MAX(id),0) FROM messages").fetchone()[0]
            self.s._log(db, self.now, USER, legacy_task, "보고 허용", 3, follow=False, seen=seen)
            db.commit()
        records.append(legacy_task)

        consent_chat = fresh_chat("옛 동의")
        consent_message = self.ask(consent_chat, "scoped 동의 일. 결과는 내가 검수할게")
        consent_task = self.c.reply("elm", consent_chat, [consent_message], "맡을게요", "taking", "scoped 동의", "완료", self.at(5))["task"]["id"]
        self.classify(consent_task, "hold")
        self.c.done("elm", consent_task, 1, "completed", PLAIN, METRICS)
        self.c.withdraw_request("elm", consent_task, "확인", 2, "확인", self.at(6))
        self.c.ask_report("elm", consent_task, 3, "보고만 받을까요?")
        consent_view = self.c.task(consent_task)["report_consent"]
        self.c.act(consent_task, 3, "consent_report", basis=consent_view["basis"], scope="same", seen=consent_view["seen"])
        records.append(consent_task)

        consent_chat_declined = fresh_chat("옛 거절")
        consent_message_declined = self.ask(consent_chat_declined, "scoped 거절 일. 결과는 내가 검수할게")
        consent_task_declined = self.c.reply("elm", consent_chat_declined, [consent_message_declined], "맡을게요", "taking", "scoped 거절", "완료", self.at(5))["task"]["id"]
        self.classify(consent_task_declined, "hold")
        self.c.done("elm", consent_task_declined, 1, "completed", PLAIN, METRICS)
        self.c.withdraw_request("elm", consent_task_declined, "확인", 2, "확인", self.at(6))
        self.c.ask_report("elm", consent_task_declined, 3, "보고만 받을까요?")
        consent_view_declined = self.c.task(consent_task_declined)["report_consent"]
        self.c.act(consent_task_declined, 3, "decline_report", basis=consent_view_declined["basis"])
        records.append(consent_task_declined)

        hw = fresh_chat("옛 경고")
        ww = self.ask(hw, "typed 경고 부탁")
        self.c.reply("elm", hw, [ww], "곧 보내드릴게요.", "answered", contract=dict(v=1, responsibility="deliver"))

        for kind, review in (("legacy", None), ("delivery", "required"), ("objective", "report")):
            words = [self.ask(self.above, f"{kind} 일")]
            task = self.take(kind, words=words, destination="", **({"review": review} if review and kind != "legacy" else {}))
            if kind == "objective":
                self.s.note("elm", task, "표본 대조", METRICS, FINDING)
            records.append(task)
        with closing(self.s._connect()) as db:
            db.execute("DROP TABLE placed")
            db.commit()
        before, states = self.rows_but_placed(), [self.s.get(t)["state"] for t in records]
        again = Chats(self.s)
        for task in records:
            again.task(task), again.about(task)
        for chat in again.state()["chats"]:
            again.show(chat["id"])
        self.assertEqual((self.rows_but_placed(), [self.s.get(t)["state"] for t in records]), (before, states))
        self.assertEqual((states, self.table("placed")), (["open"] * len(records), []))
        self.assertEqual(again.task(legacy_task)["report_consent"]["granted"]["scope"], "same")
        self.assertEqual(again.task(consent_task)["report_consent"]["granted"]["scope"], "same")
        self.assertIsNone(again.task(consent_task_declined)["report_consent"]["granted"])
        self.assertEqual(again.warnings("elm")["total"], 1)
        self.assertGreater(again.about(records[-1])["work_contract"]["evidence_event"], 0)
        with closing(self.s._connect()) as db:
            self.assertEqual([r[0] for r in db.execute("PRAGMA integrity_check")], ["ok"])
            self.assertEqual(list(db.execute("PRAGMA foreign_key_check")), [])


class Later(PlacedCase):
    """What the user says or leaves open afterwards, where it was asked and where the work is."""

    def say_later(self, where, how, task):
        chat = getattr(self, where)
        if how == "unanswered":
            self.ask(chat, "잠깐, 하나 더")
        elif how == "judge":
            said = self.ask(chat, "결과는 내가 검수할게")
            self.c.reply("elm", chat, [said], "네", "answered", contract=NONE)
        elif how == "question":
            self.c.contact("elm", "question", "방식", "어느 쪽?", chat=chat)
        elif how == "promise":
            self.c.contact("elm", "notice", "예고", "곧 알려드릴게요", chat=chat, contract=dict(v=1, responsibility="deliver"))

    def test_both_conversations_hold_a_typed_report(self):
        for route in ROUTES:
            for kind in ("delivery", "objective"):
                for where in ("above", "there"):
                    for how in ("unanswered", "judge", "question", "promise"):
                        with self.subTest(route=route, kind=kind, where=where, how=how):
                            self.setUp()
                            task = self.take(kind, route)
                            self.say_later(where, how, task)
                            self.held_back(task, self.statement(task, kind))

    def test_both_conversations_hold_a_report_without_a_contract(self):
        for route in ROUTES:
            for where in ("above", "there"):
                for how in ("unanswered", "judge"):
                    with self.subTest(route=route, where=where, how=how):
                        self.setUp()
                        task = self.take("legacy", route)
                        self.say_later(where, how, task)
                        self.held_back(task, None)

    def test_where_it_was_asked_still_counts_after_the_task_was_moved(self):
        task = self.take("legacy")
        self.move(task, self.c.open("elm", "옮겨도 됨")["id"])
        self.held_back(task, None)
        self.held_back(task, self.late(task))
        self.setUp()
        for how in ("unanswered", "judge"):
            for where in ("above", "there"):
                with self.subTest(how=how, where=where):
                    self.setUp()
                    task = self.take("legacy")
                    self.move(task, self.c.open("elm", "다른 곳")["id"])
                    self.say_later(where, how, task)
                    self.held_back(task, None)

    def test_words_between_the_request_and_a_later_word_in_the_branch_still_count(self):
        """Said where it was asked after the request but before the last words of the branch, so no single last number sees it."""
        said = self.ask(self.above, "아, 잠깐만")
        here = self.ask(self.there, "표도 넣어 줘")
        task = self.register([self.word, here], report_only=True, contract=PLAN)["task"]["id"]
        self.c.reply("elm", self.above, [self.word], "네", "answered", task=task, contract=HELD)
        self.c.reply("elm", self.there, [here], "네", "answered", task=task, contract=HELD)
        self.held_back(task, result(self.word, here))
        self.c.reply("elm", self.above, [said], "네", "answered", contract=NONE)  # answered, and it asks for no review
        self.classify(task)
        self.assertEqual(self.report(task, result(self.word, here))["task"]["result"], "completed")

    def another(self):
        """Another task of that conversation, from words said before the request, so that it adds no later word."""
        older = self.table("messages", "chat=? AND sender=?", int(self.above[2:]), USER)[0]["id"]
        return self.register([older], "", "장보기")["task"]["id"]

    def test_words_the_user_named_for_another_task_are_set_apart(self):
        for kind in ("delivery", "objective"):
            with self.subTest(kind=kind):
                self.setUp()
                other = self.another()
                task = self.take(kind)
                self.c.say(self.above, "우유도", other)
                said = self.c.read(self.above)["waiting"][-1]["id"]
                self.c.reply("elm", self.above, [said], "네", "answered", task=other, contract=HELD)
                self.assertEqual(self.report(task, self.statement(task, kind))["task"]["result"], "completed")

    def test_a_choice_or_an_answer_in_the_branch_is_waited_for_and_then_answered(self):
        for kind in KINDS:
            for how in ("open", "chosen", "asked", "answered"):
                with self.subTest(kind=kind, how=how):
                    self.setUp()
                    task = self.take(kind)
                    if how in ("open", "chosen"):
                        choice = self.c.propose("elm", task, "기준", ["가", "나"], "", "이유")["decision"]["id"]
                        if how == "chosen":
                            self.c.decide(choice, "가")
                    else:
                        question = self.c.contact("elm", "question", "기준", "몇 건?", task)["contact"]
                        if how == "answered":
                            self.c.answer(question, "열 건")
                    self.held_back(task, self.statement(task, kind))
                    if how in ("chosen", "answered"):  # the user's own choice, answered, leaves nothing open
                        for said in self.c.read(self.there)["waiting"]:
                            self.c.reply("elm", self.there, [said["id"]], "네", "answered", task=task, contract=HELD if kind != "legacy" else None)
                        self.classify(task)
                        self.assertEqual(self.report(task, self.statement(task, kind))["task"]["result"], "completed")

    def test_a_button_on_another_tasks_card_is_that_tasks_and_bare_words_hold_until_answered(self):
        """Where it was asked, what the user names for another task stays with it, as in one conversation."""
        for kind in ("delivery", "objective"):
            for bare in (False, True):
                with self.subTest(kind=kind, bare=bare):
                    self.setUp()
                    other = self.another()
                    task = self.take(kind)
                    choice = self.c.propose("elm", other, "가게", ["가", "나"], "", "이유")["decision"]["id"]
                    self.c.decide(choice, "가")
                    if bare:
                        said = self.ask(self.above, "그걸로 해")
                        self.held_back(task, self.statement(task, kind))
                        self.c.reply("elm", self.above, [said], "네", "answered", contract=NONE)
                        self.classify(task)
                    self.assertEqual(self.report(task, self.statement(task, kind))["task"]["result"], "completed")


class Consent(PlacedCase):
    def withdrawn(self):
        task = self.take("delivery", review="required")
        self.c.done("elm", task, 1, "completed", FINDING, METRICS, contract=result(self.word))
        self.c.withdraw_request("elm", task, "재점검", 2, "점검", self.at(5))
        self.c.ask_report("elm", task, 3, "보고만 받을까요?")
        return task, self.c.task(task)["report_consent"]

    def agreed(self):
        task, view = self.withdrawn()
        self.c.act(task, 3, "consent_report", basis=view["basis"], scope="same", seen=view["seen"])
        contract = self.c.about(task)["work_contract"]
        return task, result(self.word, consent=contract["consent"], prior_event=contract["prior_event"])

    def test_the_users_button_lets_it_be_told_in_the_branch(self):
        task, statement = self.agreed()
        self.assertEqual(self.report(task, statement, turn=3)["task"]["result"], "completed")

    def test_anything_said_or_left_open_in_either_place_afterwards_stops_it(self):
        for where in ("above", "there"):
            for how in ("answered", "unanswered", "question", "promise"):
                with self.subTest(where=where, how=how):
                    self.setUp()
                    task, statement = self.agreed()
                    chat = getattr(self, where)
                    if how in ("answered", "unanswered"):
                        said = self.ask(chat, "아니, 내가 볼게")
                        if how == "answered":
                            self.c.reply("elm", chat, [said], "네", "answered", contract=NONE)
                    elif how == "question":
                        self.c.contact("elm", "question", "방식", "어느 쪽?", chat=chat)
                    else:
                        self.c.contact("elm", "notice", "예고", "곧 알려드릴게요", chat=chat, contract=dict(v=1, responsibility="deliver"))
                    self.held_back(task, statement, turn=3)

    def test_words_after_the_screen_was_read_leave_no_consent(self):
        for where in ("above", "there"):
            with self.subTest(where=where):
                self.setUp()
                task, view = self.withdrawn()
                said = self.ask(getattr(self, where), "잠깐")
                self.c.reply("elm", getattr(self, where), [said], "네", "answered", contract=NONE)
                self.nothing_written(self.c.act, task, 3, "consent_report", basis=view["basis"], scope="same", seen=view["seen"])

    def test_a_no_stays_a_no_and_a_reviewed_result_is_not_retold(self):
        task, view = self.withdrawn()
        self.c.act(task, 3, "decline_report", basis=view["basis"])
        self.held_back(task, result(self.word), turn=3)


class Wire(unittest.TestCase):
    """Both fields together over MCP, against the real process."""
    setUpClass = classmethod(test_server.Live.setUpClass.__func__)
    call, ok, browser = test_server.Live.call, test_server.Live.ok, test_server.Live.browser

    def test_destination_and_contract_both_reach_the_record_by_either_tool(self):
        client = self.browser()
        send = lambda path, **data: client.post("/api/" + path, json=data, headers={"Origin": self.url}).json()
        for route in ROUTES:
            with self.subTest(route=route):
                above = send("chats", who="elm", text=PILOT, title=f"측정 {route}")["id"]
                word = self.ok("elm", "read_chat", chat=above)["waiting"][-1]["id"]
                there = self.ok("elm", "open_chat", title=f"갈래 {route}", message=word)["id"]
                if route == "reply":
                    task = self.ok("elm", "reply", chat=above, messages=[word], text="측정할게요.", result="taking", title="첫 후보",
                                   done_when="측정 보고", next_check="2099-01-01T09:00:00+09:00", report_only=True, destination=there,
                                   contract=dict(v=1, responsibility="take", plan=EXTERNAL))["task"]["id"]
                else:
                    task = self.ok("elm", "create_task", title="첫 후보", goal="합성 표본 측정", done_when="측정 보고", worker="elm",
                                   user_messages=[word], next_check="2099-01-01T09:00:00+09:00", report_only=True, destination=there,
                                   contract=EXTERNAL)["task"]["id"]
                    self.ok("elm", "reply", chat=above, messages=[word], task=task, text="측정할게요.", result="answered", contract=HELD)
                test_server.classify(self, task)
                self.ok("elm", "add_note", task=task, text="표본 대조", summary=FINDING, evidence=METRICS)
                info = self.ok("elm", "get_record", ref=task)["work_contract"]
                self.assertEqual((info["origin"], f"H-{info['chat']}"), ({"chat": int(above[2:]), "messages": [word]}, there))
                done = dict(task=task, turn=1, outcome="completed", summary=FINDING, evidence=METRICS, report_only=True,
                            contract=attested(word, info["evidence_event"]))
                self.assertTrue(self.call("lark", ("done", done))[0].isError)
                self.assertEqual(self.ok("elm", "done", **done)["task"]["result"], "completed")
                shown = client.get("/api/chats/" + there).json()
                self.assertEqual([m["text"] for m in shown["messages"] if m.get("attested")], [FINDING])
                self.assertNotIn(FINDING, client.get("/api/chats/" + above).text.split('"tasks"')[0])


@unittest.skipUnless(test_ui.sync_playwright, "playwright is not installed")
class Screens(test_ui.Page):
    def test_the_report_is_read_in_the_branch_and_found_from_the_words(self):
        errors = []
        engines = list(test_ui.AskedAgain.engines(self))
        self.assertEqual([name for name, _ in engines], ["chrome", "webkit"])
        for name, engine in engines:
            for width in (390, 1200):
                with self.subTest(engine=name, width=width):
                    above = self.c.start("elm", PILOT, title=f"측정 {name} {width}")["id"]
                    word = self.c.read(above)["waiting"][-1]["id"]
                    there = self.c.open("elm", f"갈래 {name} {width}", message=word)["id"]
                    task = self.c.reply("elm", above, [word], "갈래에서 측정할게요.", "taking", "후보", "측정",
                                        datetime.now(timezone.utc) + timedelta(hours=1), report_only=True, destination=there,
                                        contract=dict(v=1, responsibility="take", plan=EXTERNAL))["task"]["id"]
                    self.classify(task)
                    self.c.s.note("elm", task, "표본 대조", METRICS, FINDING)
                    self.c.done("elm", task, 1, "completed", FINDING, METRICS, report_only=True,
                                contract=attested(word, self.c.about(task)["work_contract"]["evidence_event"]))
                    page = test_ui.AskedAgain.at(self, engine, width, "#chat/" + above, errors)
                    said = page.locator(f'[data-message="{word}"]')
                    said.wait_for()
                    self.assertEqual(page.locator(".bubble", has_text=FINDING).count(), 0)
                    line = page.locator(".message", has=page.locator(".bubble", has_text=PILOT)).locator(".fate")
                    line.tap() if width == 390 else line.click()
                    page.wait_for_url(f"**#chat/{there}**")
                    page.locator(".bubble", has_text=FINDING).wait_for()
                    page.locator(".fate", has_text="사용자가 수락한 기록은 없어요").wait_for()
                    test_ui.AskedAgain.fits(self, page)
                    proof = page.get_by_role("link", name="근거 보기")
                    proof.tap() if width == 390 else proof.click()
                    page.wait_for_url("**/#task/" + task)
                    page.locator(".evidence li", has_text=METRICS[0]).first.wait_for()
                    self.assertEqual(page.get_by_role("button", name="수락하고 끝내기").count(), 0)
                    test_ui.AskedAgain.fits(self, page)
                    self.assertEqual(errors, [])
                    page.context.close()


if __name__ == "__main__":
    unittest.main()
