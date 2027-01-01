"""What the words of a message may change, and every place in the program that reads them.

Words are the user's own or an assistant's; the program mostly stores them without looking. Where it does look, the looking is listed below, so that a
new reading of words, or one that is no longer there, is seen in review. `scripts/compare_body_authority.py` compares what is allowed across revisions.
All records and words here are synthetic.
"""
import ast
from collections import Counter
from contextlib import closing
from pathlib import Path
import re
import unittest

import contracts as ct
from store import USER
from test_chat import ChatCase

QUOTED_WORDS = "인용문·코드 블록"
OTHER_NUMBER = "다른 작업 번호를 언급한"
NOT_THE_WORDS = "작업이 끝난 뒤 사용자가 이 작업을"


def span(text, quote):
    start = text.index(quote)
    return quote, start, start + len(quote)


class Two(ChatCase):
    """A branch with two pieces of work, T-1 and T-2, each taken on the user's words and answered."""

    def setUp(self):
        super().setUp()
        self.here = self.c.open("elm", "합성 갈래")["id"]
        self.first, self.first_answer = self.work("표 정리")
        self.second, self.second_answer = self.work("목록 정리")
        self.processed(self.first)  # also what was said for the second one

    def one(self, sql, *args):
        with closing(self.s._connect()) as db:
            return db.execute(sql, args).fetchone()[0]

    def words(self, text, **more):
        self.now += 60
        self.c.say(self.here, text, **more)
        return self.one("SELECT MAX(id) FROM messages WHERE sender='user'")

    def answer(self, message, text="네, 확인했어요.", **more):
        self.now += 60
        self.c.reply("elm", self.here, [message] if isinstance(message, int) else message, text, "answered", **more)
        return self.one("SELECT MAX(id) FROM messages WHERE sender='elm'")

    def legacy_answer(self, message, text):
        """Construct an old untyped loose row after sending, without inferring it anew."""
        ident = self.answer(message, text)
        with closing(self.s._connect()) as db:
            db.execute("UPDATE messages SET task=NULL, loose=1 WHERE id=?", (ident,))
            db.commit()
        return ident

    def work(self, title):
        message = self.words(f"{title} 해 줘")
        task = self.c.reply("elm", self.here, [message], "맡겠습니다.", "taking", title, "끝", self.at(400))["task"]["id"]
        answer = self.one("SELECT MAX(id) FROM messages WHERE sender='elm'")
        self.processed(task)
        return task, answer

    def turn(self, task):
        return self.one("SELECT turn FROM tasks WHERE id=?", int(task[2:]))

    def processed(self, task):
        for item in self.c.about(task)["review_terms"]["pending_inputs"]:
            text = item["text"]
            self.c.record_review_term("elm", task, self.turn(task), "no_effect", item.get("source_message"), text, 0, len(text),
                                      source_event=item.get("source_event"), reason="합성 원문 대조")

    def pending(self, task):
        return [x.get("source_message") for x in self.c.about(task)["review_terms"]["pending_inputs"]]

    def term(self, term, message, text, quote=None, task=None, scope="task", **more):
        q, start, end = span(text, quote or text)
        task = task or self.first
        return self.c.record_review_term("elm", task, self.turn(task), term, message, q, start, end, scope=scope, **more)

    def held(self, message, text, quote=None, task=None):
        out = self.term("hold", message, text, quote, task)
        self.assertEqual((out["review_terms"]["state"], out["review_terms"]["scope"]), ("held", "task"))

    def report(self, task=None):
        task = task or self.first
        sources = [x["id"] for x in self.c.about(task)["asked"]]
        return self.c.done("elm", task, self.turn(task), "completed", "정리함", ["표"], report_only=True,
                           contract=dict(v=1, scope="delivery", outside="none", late=True, status="completed", pending=[], follow_up="none", sources=sources))

    def submitted(self):
        """A completed result of T-1 taken back: what a release or hold of one result is about."""
        self.c.done("elm", self.first, 1, "completed", "정리함", ["표"])
        result = self.one("SELECT MAX(id) FROM events WHERE ref=? AND action='끝냄'", self.first)
        self.c.withdraw_request("elm", self.first, "한 번 더 확인", 2, "확인", self.at(400))
        return result

    def further(self):
        """An answer of mine that names no work, under an answer about T-1: a reply to it reaches T-1 only up the thread."""
        between = self.words("중간에 하나만 물을게?", reply_to=self.first_answer)
        told = self.answer(between, "네, 맞아요.")
        self.processed(self.first)
        return told


class Hold(Two):
    """A task-wide hold only adds a review: the user's words may ground it wherever they stand in the message."""

    def quoted(self, text, quote):
        m = self.words(text, task=self.first)
        self.held(m, text, quote)
        self.assertNotIn(m, self.pending(self.first))

    def test_in_double_quotes(self):
        self.quoted('"검수 필요"라고 적어 줘', "검수 필요")

    def test_in_typographic_quotes(self):
        self.quoted("“내가 볼게”라고 전해 달래", "내가 볼게")

    def test_in_a_blockquote(self):
        self.quoted("> 내가 볼게\n이건 옮긴 말이야", "내가 볼게")

    def test_in_a_code_block(self):
        self.quoted("```\n내가 확인하고 끝내\n```", "내가 확인하고 끝내")

    def test_in_an_indented_block(self):
        self.quoted("아래처럼 해\n\n    내가 확인할게", "내가 확인할게")

    def test_it_keeps_the_report_back(self):
        text = '"검수 필요"라고 적어 줘'
        m = self.words(text, task=self.first)
        self.held(m, text, "검수 필요")
        self.answer(m)
        self.refused("검수가 필요합니다|내가 직접|검수", self.report)

    def test_a_later_direct_release_still_lifts_it(self):
        text = "> 내가 볼게"
        m = self.words(text, task=self.first)
        self.held(m, text, "내가 볼게")
        self.answer(m)
        release = self.words("T-1은 검수 없이 보고해 줘", task=self.first)
        self.assertEqual(self.term("release", release, "T-1은 검수 없이 보고해 줘")["review_terms"]["state"], "released")

    def test_one_result_still_takes_no_quoted_words(self):
        result = self.submitted()
        text = '"이 결과만 내가 볼게"'
        m = self.words(text, task=self.first)
        self.refused(QUOTED_WORDS, self.term, "hold", m, text, "이 결과만 내가 볼게", scope="result", result_event=result)

    def test_a_release_still_takes_no_quoted_words(self):
        text = '"검수 없이 보고해" 하지는 마'
        m = self.words(text, task=self.first)
        self.refused(QUOTED_WORDS, self.term, "release", m, text, "검수 없이 보고해")

    def test_a_standing_role_still_takes_no_quoted_words(self):
        text = "```\n앞으로 이 갈래에서는 맞춤법 상시 검토 맡아 줘\n```"
        m = self.words(text)
        q, start, end = span(text, "맞춤법 상시 검토 맡아 줘")
        self.refused(QUOTED_WORDS, self.c.standing_create, "elm", self.here, "맞춤법", "맞춤법 검토", m, q, start, end)

    def test_the_quote_is_still_literal(self):
        text = '"검수 필요"'
        m = self.words(text, task=self.first)
        self.refused("원문과 인용 위치", self.c.record_review_term, "elm", self.first, 1, "hold", m, "검수필요", 1, 6)

    def test_the_words_are_still_the_users_own(self):
        self.refused("해당 작업의 원문", self.term, "hold", self.first_answer, "맡겠습니다.")

    def test_words_put_on_other_work_still_do_not_reach(self):
        text = '"검수 필요"'
        m = self.words(text, task=self.second)
        self.refused("해당 작업의 원문", self.term, "hold", m, text, "검수 필요")

    def test_the_turn_and_the_assistant_still_count(self):
        text = '"검수 필요"'
        m = self.words(text, task=self.first)
        self.refused("현재 turn", self.c.record_review_term, "elm", self.first, 2, "hold", m, "검수 필요", 1, 6)
        self.refused("내가 맡아", self.c.record_review_term, "lark", self.first, 1, "hold", m, "검수 필요", 1, 6)

    def test_up_the_thread_it_may_name_only_other_work(self):
        told = self.further()
        text = "T-2 말고 이건 내가 볼게"
        m = self.words(text, reply_to=told)
        self.held(m, text)
        self.assertIn(m, self.pending(self.second))  # the other task is still asked about these words

    def test_up_the_thread_neither_one_result_nor_a_release_takes_other_numbers(self):
        result = self.submitted()
        told = self.further()
        text = "T-2 말고 이 결과만 내가 볼게"
        m = self.words(text, reply_to=told)
        self.refused(OTHER_NUMBER, self.term, "hold", m, text, scope="result", result_event=result)
        self.refused(OTHER_NUMBER, self.term, "release", m, text)

    def test_said_on_their_own_other_numbers_still_refuse(self):
        text = "T-2 말고 이건 내가 볼게"
        m = self.words(text)
        self.refused(OTHER_NUMBER, self.term, "hold", m, text)

    def test_a_thread_through_other_work_still_refuses(self):
        other = self.words("목록은 어때?", reply_to=self.second_answer)
        told = self.answer(other, "네, 진행 중이에요.")
        both = self.words("표도 같이 봐", reply_to=self.first_answer)
        self.answer([both], "네.")
        self.processed(self.first)
        text = "T-2 말고 이건 내가 볼게"
        m = self.words(text, reply_to=told)
        if m in self.pending(self.first):
            self.refused(OTHER_NUMBER, self.term, "hold", m, text)
        else:
            self.refused("해당 작업의 원문", self.term, "hold", m, text)


class PartialQuote(Two):
    """Part of a message grounds nothing that needs the whole of it, and the refusal says why."""

    def test_no_effect_needs_the_whole_message(self):
        text = "표 고마워. 내가 볼게"
        m = self.words(text, task=self.first)
        self.refused("원문 전체를 no_effect", self.term, "no_effect", m, text, "표 고마워.", reason="합성")

    def test_a_release_needs_the_whole_command(self):
        text = "T-1은 검수 없이 보고해 줘. 그리고 제목도 바꿔"
        m = self.words(text, task=self.first)
        self.refused("명시적인 전체 지시", self.term, "release", m, text, "검수 없이 보고해 줘")

    def test_a_standing_change_needs_the_whole_message(self):
        text = "이 작업을 지속 역할로 바꿔 줘. 급하진 않아"
        m = self.words(text, task=self.first)
        part = "이 작업을 지속 역할로 바꿔 줘"
        self.refused("일부 발췌로는 전환할 수 없", self.c.standing_convert, "elm", self.first, 1, source_message=m,
                     quote=part, quote_start=0, quote_end=len(part))

    def test_one_result_needs_the_whole_command(self):
        result = self.submitted()
        text = "이 결과만 내가 볼게. 나머지는 알아서"
        m = self.words(text, task=self.first)
        self.refused("결과 한정 직접 명령만", self.term, "hold", m, text, "이 결과만 내가 볼게", scope="result", result_event=result)

    def test_a_task_hold_takes_part_of_the_message(self):
        text = "표는 잘 봤어. 끝내기 전에 내가 볼게"
        m = self.words(text, task=self.first)
        self.held(m, text, "끝내기 전에 내가 볼게")


class Reopen(Two):
    """Another task's number stands in the way of reopening unless the user put those very words on this one."""
    TEXT = "T-2 것처럼 표 제목도 고쳐 줘"

    def setUp(self):
        super().setUp()
        self.now += 60
        self.report(self.first)

    def revise(self, message, task=None):
        self.now += 60
        return self.c.reply("elm", self.here, [message], "고칠게요.", "answered", task=task or self.first, review_action="revise",
                            review_turn=self.turn(task or self.first), next_action="수정", next_check=self.at(400))

    def state(self, task):
        return (self.one("SELECT state FROM tasks WHERE id=?", int(task[2:])), self.turn(task))

    def test_words_the_user_put_on_it_reopen_it(self):
        other = self.state(self.second)
        m = self.words(self.TEXT, task=self.first)
        self.assertEqual([x["task"] for x in self.c.read(self.here, me="elm")["can_go_on"]["tasks"]], [self.first])
        self.assertTrue(self.revise(m)["reopened"])
        self.assertEqual(self.state(self.first)[0], "open")
        self.assertEqual(self.state(self.second), other)
        self.assertIn(m, self.pending(self.second))  # still to be checked for T-2
        self.assertEqual(self.c.about(self.second)["review_terms"]["state"], "default_report")

    def test_a_reply_alone_does_not(self):
        m = self.words(self.TEXT, reply_to=self.first_answer)
        self.refused(NOT_THE_WORDS, self.revise, m)
        self.assertNotIn("can_go_on", self.c.read(self.here, me="elm"))

    def test_plain_words_do_not(self):
        m = self.words(self.TEXT)
        self.refused(NOT_THE_WORDS, self.revise, m)

    def test_words_put_on_other_work_do_not(self):
        m = self.words("T-1 것처럼 목록도 고쳐 줘", task=self.second)
        self.refused(NOT_THE_WORDS, self.revise, m)

    def test_selected_words_answering_other_work_do_not(self):
        m = self.words(self.TEXT, task=self.first, reply_to=self.second_answer)
        self.refused(NOT_THE_WORDS, self.revise, m)

    def test_words_already_dealt_with_do_not(self):
        m = self.one("SELECT MIN(id) FROM messages WHERE sender='user'")
        self.refused("이미 처리한 메시지", self.revise, m)

    def test_without_another_number_nothing_changed(self):
        self.assertTrue(self.revise(self.words("표 제목도 고쳐 줘", task=self.first))["reopened"])


class Order(Two):
    def test_hold_then_reopen_then_title_then_screen(self):
        text = '"끝내기 전에 내가 볼게"라고 했지'
        m = self.words(text, task=self.second)
        self.held(m, text, "끝내기 전에 내가 볼게", task=self.second)
        self.answer(m)
        self.now += 60
        self.report(self.first)
        again = self.words("T-2 것처럼 고쳐 줘", task=self.first)
        self.now += 60
        self.c.reply("elm", self.here, [again], "고칠게요.", "answered", task=self.first, review_action="revise", review_turn=self.turn(self.first),
                     next_action="수정", next_check=self.at(400))
        self.c.change("elm", self.here, "표")
        more = self.words("언제 돼?", task=self.first)
        loose = self.legacy_answer(more, "내일 알려드릴게요.")
        shown = self.c.show(self.here)
        self.assertEqual(shown["chat"]["title"], "표")
        self.assertEqual({x["id"]: x.get("said_under") for x in shown["messages"]}[loose], self.first)
        self.assertEqual(self.c.about(self.second)["review_terms"]["state"], "held")


class Titles(Two):
    def auto(self, ref):
        return self.one("SELECT auto FROM chats WHERE id=?", int(ref[2:]))

    def title(self, ref):
        return self.one("SELECT title FROM chats WHERE id=?", int(ref[2:]))

    def test_a_short_title_of_the_assistant_is_its_name(self):
        ref = self.c.open("elm", "응")["id"]
        self.assertEqual((self.title(ref), self.auto(ref)), ("응", 1))
        self.assertNotIn("title_hint", self.c.read(ref, me="elm"))
        out = self.c.change("elm", ref, "ㅇㅋ")
        self.assertEqual((self.title(ref), self.auto(ref), "title_hint" in out), ("ㅇㅋ", 1, False))

    def test_a_name_of_the_user_stays(self):
        self.c.change(USER, self.here, "응")
        self.refused("사용자가 정한", self.c.change, "elm", self.here, "비서가 지은 이름")
        self.c.change("elm", self.here, "응")
        self.assertEqual(self.auto(self.here), 0)

    def test_words_taken_from_the_body_are_for_now(self):
        ref = self.c.open("elm", message=self.words("제주 숙소 알아봐 줘"), contract=dict(v=1, source="excerpt"))["id"]
        self.assertEqual((self.title(ref), self.auto(ref)), ("제주 숙소 알아봐 줘", 3))

    def test_a_placeholder_from_before_is_still_read_as_one(self):
        with closing(self.s._connect()) as db:
            db.execute("UPDATE chats SET title='ㅇㅋ',auto=2 WHERE id=?", (int(self.here[2:]),))
            db.commit()
        self.assertIn("title_hint", self.c.read(self.here, me="elm"))


class SaidUnder(Two):
    """A loose answer is shown under the task of the words it answers, when the user put them all there. Only shown."""
    LOOSE = "내일 알려드릴게요."

    def under(self, message):
        shown = self.c.show(self.here)
        found = {x["id"]: x.get("said_under") for x in shown["messages"]}[message]
        if found:
            self.assertIn(found, shown["tasks"])
        return found

    def stored(self, message):
        return self.one("SELECT task FROM messages WHERE id=?", message)

    def test_all_the_words_on_one_task(self):
        a, b = self.words("언제 돼?", task=self.first), self.words("표는?", task=self.first)
        loose = self.legacy_answer([a, b], self.LOOSE)
        self.assertEqual((self.under(loose), self.stored(loose)), (self.first, None))

    def test_nothing_is_written_and_the_warning_stays(self):
        loose = self.legacy_answer(self.words("언제 돼?", task=self.first), self.LOOSE)
        before, asked = self.rows(), self.pending(self.first)
        self.under(loose)
        self.assertEqual((self.rows(), self.pending(self.first)), (before, asked))
        self.assertNotIn(loose, [w["message"] for w in self.c.warnings("elm")["warnings"]])
        read = self.c.read(self.here, me="elm")
        self.assertNotIn("said_under", str(read))

    def test_one_already_settled_keeps_its_label(self):
        loose = self.legacy_answer(self.words("언제 돼?", task=self.first), self.LOOSE)
        self.c.dismiss(loose)
        self.assertEqual(self.under(loose), self.first)

    def test_a_reply_alone_names_none(self):
        self.assertIsNone(self.under(self.answer(self.words("언제 돼?", reply_to=self.first_answer), self.LOOSE)))

    def test_two_tasks_name_none(self):
        a, b = self.words("언제 돼?", task=self.first), self.words("목록은?", task=self.second)
        self.assertIsNone(self.under(self.answer([a, b], self.LOOSE)))

    def test_one_of_the_words_without_a_task_names_none(self):
        a, b = self.words("언제 돼?", task=self.first), self.words("그리고?")
        self.assertIsNone(self.under(self.answer([a, b], self.LOOSE)))

    def test_one_with_a_contract_is_left_alone(self):
        m = self.words("언제 돼?")
        self.now += 60
        self.c.reply("elm", self.here, [m], self.LOOSE, "answered", contract=dict(v=1, responsibility="deliver"))
        loose = self.one("SELECT MAX(id) FROM messages WHERE sender='elm'")
        with closing(self.s._connect()) as db:  # as if the user had put these words on the task: the contract alone keeps the label off
            db.execute("INSERT INTO own_tasks VALUES(?,?)", (m, int(self.first[2:])))
            db.commit()
        self.assertIsNone(self.under(loose))

    def test_one_that_promises_nothing_has_its_task_already(self):
        m = self.words("언제 돼?", task=self.first)
        said = self.answer(m, "네, 맞아요.", task=self.first)
        self.assertEqual((self.under(said), self.stored(said)), (None, int(self.first[2:])))

    def test_untyped_reply_has_no_implicit_stored_task_for_any_wording(self):
        for text in ("네, 맞아요.", "이미 결과를 알려드렸어요.", "다른 일을 끝내고 알려드릴게요."):
            with self.subTest(text=text):
                message = self.words("언제 돼?", task=self.first)
                said = self.answer(message, text)
                self.assertEqual(self.stored(said), None)
                self.assertEqual(self.under(said), self.first)
                self.assertEqual(self.c.task(self.first)["worker"], "elm")


# The same outcome whatever the user wrote.
class NameAsProof(ChatCase):
    """A branch named by the assistant in a word that says nothing is shown by that name, and clearing a warning reads the name it had before such names
    were kept: every line of CASES is what the version before answered."""

    # what the promise calls the branch, whether that clears it, and how the branch came by its names
    CASES = (
        ("좋아", False, dict(opened="좋아")),
        ("좋아", True, dict(opened="좋아", contract=True)),
        ("청록 도면", True, dict(opened="청록 도면")),
        ("좋아", True, dict(opened="임시 도면", then="좋아")),
        ("좋아", True, dict(opened="임시 도면", then="좋아", contract=True)),
        ("청록 도면", True, dict(opened="좋아", then="청록 도면")),
        ("좋아", True, dict(opened="좋아", then="좋아")),
        ("좋아", False, dict(opened="좋아", task="표 정리")),
        ("표 정리", True, dict(opened="좋아", task="표 정리")),
        ("좋아", False, dict(opened="임시 도면", then="좋아", task="표 정리")),
        ("표 정리", True, dict(opened="임시 도면", then="좋아", task="표 정리")),
        ("표 정리", False, dict(opened="표 정리", sibling="표 정리")),  # a name alone must lead to one branch
        ("좋아", True, dict(opened="좋아", user="좋아")),
        ("청록 도면", True, dict(opened="좋아", user="청록 도면")),
        ("좋아", True, dict(opened="임시 도면", stored=("좋아", 2))),  # a file from before
        ("좋아", True, dict(opened="임시 도면", stored=("좋아", 1))),
    )

    def asked(self, chat, text):
        self.now += 60
        self.c.say(chat, text)
        return self.c.read(chat)["waiting"][-1]["id"]

    def take(self, chat, title):
        self.c.reply("elm", chat, [self.asked(chat, "이것도 해 줘")], "해 둘게요.", "taking", title, "끝", self.at((self.now - self.at(0).timestamp()) / 3600 + 2))

    def clears(self, name, opened, contract=False, then="", task="", sibling="", user="", stored=()):
        """True where the warning goes on the word of what was told in the branch. Refused, nothing is written."""
        source = self.c.open("elm", "합성 질의")["id"]
        m = self.asked(source, "확인해 줘")
        self.c.reply("elm", source, [m], f"‘{name}’ 갈래에서 결과를 알려드릴게요.", "answered", nothing_left=True)
        ident = self.c.show(source)["messages"][-1]["id"]
        with closing(self.s._connect()) as db:
            db.execute("UPDATE messages SET loose=1 WHERE id=?", (ident,))
            db.commit()
        self.c.flag(ident)  # explicit user restoration makes it active and protected
        warning = next(w for w in self.c.warnings("elm")["warnings"] if w["message"] == ident)
        naming = dict(contract=dict(v=1, source="assistant")) if contract else {}
        child = self.c.open("elm", opened, message=warning["message"], **naming)["id"]
        if then:
            self.c.change("elm", child, then, **naming)
        if user:
            self.c.change(USER, child, user)
        if stored:
            with closing(self.s._connect()) as db:
                db.execute("UPDATE chats SET title=?,auto=? WHERE id=?", (*stored, int(child[2:])))
                db.commit()
        if task:
            self.take(child, task)
        if sibling:
            self.take(self.c.open("elm", "좋아", message=warning["message"])["id"], sibling)
        self.c.contact("elm", "notice", "결과", f"{name} 확인을 완료했습니다.", chat=child, repeat_reason="새 근거")
        before = self.rows()
        try:
            self.c.settle_warning("elm", warning["message"], warning["seen"], "done", "갈래에서 전달", said=self.c.show(child)["messages"][-1]["id"])
        except ct.Refused:
            self.assertEqual(before, self.rows())
            return False
        return True

    def test_every_way_to_a_name(self):
        for name, cleared, how in self.CASES:
            with self.subTest(name, **how):
                self.setUp()
                # Neither old positive nor negative name cases can prove a restored warning.
                self.assertFalse(self.clears(name, **how))
                self.doCleanups()

    def test_the_name_shown_is_the_one_given(self):
        ref = self.c.open("elm", "좋아")["id"]
        self.take(ref, "표 정리")  # would have renamed a branch without a name
        self.assertEqual((self.c.show(ref)["chat"]["title"], self.c.read(ref, me="elm").get("title_hint")), ("좋아", None))


BODIES = (
    "이 건은 검수할게", '"검수 필요"', "> 내가 볼게", "```\n검수 없이 보고해\n```", "T-2 말고 이건", "T-1은 검수 없이 보고해 줘",
    "이 결과만 검수 없이 보고해 줘", "이 결과만 내가 볼게", "T-99 T-2 T-1", "이 작업을 지속 역할로 바꿔 줘", "앞으로 이 갈래에서는 상시 검토 맡아 줘",
    "그냥 첫 번째로 해", "응", "ㅇㅋ ㄱㄱ", "👍", "그만해도 돼", "수락", "H-1 갈래 보관해", "내일 알려드릴게요", "검수 없이 보고해도 돼?",
    "첫 줄\n\n둘째 줄", "긴 말 " * 300, "release the review, please", "<b>굵게</b> [링크](https://example.com)", "‘T-2’",
)


class Invariance(Two):
    """Words the user put on a task do the same whatever they say: label, candidates, task-wide hold, processing, reopening, and no choice."""

    def test_table(self):
        cells = 0
        for body in BODIES:
            with self.subTest(body=body[:40]):
                self.setUp()
                m = self.words(body, task=self.first)
                loose = self.legacy_answer(m, "내일 알려드릴게요.")
                shown = {x["id"]: x for x in self.c.show(self.here)["messages"]}
                self.assertEqual(shown[loose]["said_under"], self.first)
                self.assertEqual((shown[m]["task"], shown[loose].get("task")), (self.first, None))
                self.assertEqual(self.pending(self.first), [m])
                self.held(m, body.strip())
                self.assertEqual(self.term("no_effect", m, body.strip(), reason="합성")["term"], "no_effect")
                self.assertEqual(self.one("SELECT COUNT(*) FROM events WHERE action IN ('결정','보고 동의','보고 허용')"), 0)
                cells += 6
                # On a finished task, the same words said on it reopen it.
                self.doCleanups()
                self.setUp()
                self.now += 60
                self.report(self.first)
                again = self.words(body, task=self.first)
                self.now += 60
                self.assertTrue(self.c.reply("elm", self.here, [again], "고칠게요.", "answered", task=self.first, review_action="revise",
                                             review_turn=self.turn(self.first), next_action="수정", next_check=self.at(400))["reopened"])
                cells += 1
                self.doCleanups()
        self.assertEqual(cells, len(BODIES) * 7)


# Every function of the program that looks into words or other text, and how. A line is: what it is for, where, what it does there.
# authority: decides or vetoes a record. routing: which tasks are asked. warning: promises without work. naming: titles. same: recognises the same words.
# search, display: look_back and search match, or only cut. syntax: numbers, tokens and file names, not anybody's words. migration: one finished cleanup.
INVENTORY = """
authority chat.py:<module>  re.compile*18
authority chat.py:Chats._check_quote_message  call:_is_quoted_span*1 compare*1
authority chat.py:Chats._instruction_target  call:_has_task_id*1
authority chat.py:Chats._message_bound_to_task  call:_mentioned_task_ids*1
authority chat.py:Chats._review_terms_eval  call:_exact_command*1 compare*2
authority chat.py:Chats._revision_source  call:_mentioned_task_ids*1
authority chat.py:Chats._move_request  call:_mentioned_task_ids*1
authority chat.py:Chats.record_review_term.work  _RESULT_HOLD.fullmatch*1 call:_exact_command*1 call:_mentioned_task_ids*1 compare*4
authority chat.py:Chats.standing_convert.work  _STANDING_CONVERT.fullmatch*1 compare*1
authority chat.py:Chats.standing_create.work  call:_exact_command*1
authority chat.py:Chats.standing_end.work  _STANDING_END.fullmatch*1 compare*1
authority chat.py:_command_target  call:_mentioned_task_ids*1 compare*1 str.upper*1
authority chat.py:_exact_command  compare*1
authority chat.py:_has_task_id  re.search*1
authority chat.py:_is_quoted_span  compare*3 re.findall*2 re.match*3 re.search*1
authority chat.py:_mentioned_task_ids  re.finditer*1
authority review.py:pending  compare*1
routing   chat.py:Chats.answer.work  call:_mentioned_task_ids*1
routing   chat.py:Chats.ask.work  call:_mentioned_task_ids*1
routing   chat.py:Chats.give.work  call:_mentioned_task_ids*1 call:first_line*1
routing   chat.py:Chats.shift.work  call:_mentioned_task_ids*1
routing   chat.py:Chats.say.work  call:_command_target*1 call:_mentioned_task_ids*1 compare*1
routing   chat.py:Chats.say_on_task.work  call:_mentioned_task_ids*1
warning   chat.py:Chats.change.work  call:means*1
warning   chat.py:Chats.open.work  call:means*1
warning   chat.py:Chats._child_result  call:child_delivery*1 compare*1 re.search*1
warning   chat.py:Chats._legacy_proof  call:owed*3 call:puts_away*1
warning   chat.py:Chats._put_away  call:puts_away*1
warning   chat.py:Chats.reply.work  call:means*1
warning   chat.py:_promised  GUESS.sub*1 MANNER.sub*1 QUOTED.sub*1 re.finditer*1 re.search*1 re.split*1
warning   chat.py:child_delivery  QUOTED.sub*1 call:owed*1 call:promises*2 compare*2 re.findall*1 re.search*5 re.split*2
warning   chat.py:owed  NEVER.search*1 OFFER.search*1 WHEN.search*1 WORK.search*1 call:_promised*1
warning   chat.py:promises  call:_promised*1
warning   chat.py:puts_away  MORE.search*1 OVER.search*2 PUT_AWAY.search*1 QUOTED.search*1 call:_promised*1 re.findall*1 re.search*2 str.upper*1
naming    chat.py:Chats._nameless  call:means*1
naming    chat.py:Chats.give_message.work  call:first_line*1
naming    chat.py:first_line  re.split*1
naming    chat.py:means  EMPTY.fullmatch*1 re.findall*1
naming    chat.py:preview  call:subject*1
naming    chat.py:subject  call:first_line*1 call:means*1 re.split*1
same      chat.py:Chats._written  compare*1 str.startswith*1
same      chat.py:Chats.start.begin  compare*1
same      contracts.py:Contracts._proof  sql*1
same      look_back.py:_unread  sql*2
same      purpose.py:Purposes._set_purpose  compare*1
same      steps.py:Steps._change_one  compare*1 sql*1
same      store.py:Store.contact_user  call:norm*2
same      store.py:Store.contact_user.work  compare*1
same      store.py:Store.report_check.work  call:norm*1
same      store.py:Store.start_watch  call:norm*3
search    look_back.py:lookup  call:norm*1
search    look_back.py:lookup.work  call:norm*1 compare*1
search    store.py:Store.search  call:norm*1
search    store.py:Store.search.hit  call:norm*1
search    store.py:norm  re.sub*1 str.casefold*1
display   look_back.py:_short  cut*1
display   look_back.py:lookup.work.view  cut*1
display   web.py:<module>  re.compile*1
display   web.py:disposition  re.sub*1
display   web.py:rich  LINK.finditer*1
syntax    chat.py:Chats.say  ONCE.fullmatch*1
syntax    chat.py:Chats.reference_titles  re.fullmatch*2
syntax    chat.py:Chats.sent.work  ONCE.fullmatch*1
syntax    files.py:<module>  re.compile*3
syntax    files.py:Files._send_files  REQUEST_KEY.fullmatch*1
syntax    files.py:Files.append_upload  STORED.fullmatch*1
syntax    files.py:Files.prepare_upload  SHA.fullmatch*1
syntax    files.py:open_file  STORED.fullmatch*1
syntax    files.py:remove_file  STORED.fullmatch*1
syntax    store.py:<module>  re.compile*3
syntax    store.py:Store.succeed  SUCCESSION_BASIS.fullmatch*1 SUCCESSION_ONCE.fullmatch*1
syntax    store.py:clean  SECRET.search*1
syntax    store.py:number  re.fullmatch*1
syntax    web.py:Web._logged_in  re.fullmatch*1
syntax    web.py:Web._numbered  re.fullmatch*1
syntax    web.py:Web._version_history  re.fullmatch*2
syntax    web.py:Web.upload  re.fullmatch*1
syntax    view_marks.py:<module>  re.compile*1
syntax    view_marks.py:shown  _NAMED.fullmatch*2
syntax    work_view.py:<module>  re.compile*1
syntax    work_view.py:page  CURSOR.fullmatch*1
migration review_migration.py:<module>  re.compile*6
migration review_migration.py:Snapshot.freeze  call:_command_target*1 call:_mentioned_task_ids*1
migration review_migration.py:_separate_clause  _ASIDE.fullmatch*1 compare*1
migration review_migration.py:_unportable  compare*1
migration review_migration.py:eligible  compare*1
migration review_migration.py:keeps_open  CLOSES_AFTER.finditer*1 CLOSES_BEFORE.search*1 UNSAID.match*1 re.split*1 re.sub*1
migration review_migration.py:says  UNSAID.match*1
"""
# Files that serve backups, sign-in, pictures, looks and versions, and never read a message.
NOT_ABOUT_WORDS = {"admin.py", "backup_files.py", "grants.py", "images.py", "looks.py", "mcp_contract.py", "oauth.py", "pull_backups.py", "settings.py",
                   "version_info.py"}
BODY_KEYS = {"text", "quote", "full_text", "source_text"}
BODY_NAMES = BODY_KEYS | {"words", "line", "part"}
JUDGES = {"promises", "_promised", "owed", "child_delivery", "puts_away", "first_line", "means", "preview", "subject", "_command_target", "_exact_command",
          "_has_task_id", "_mentioned_task_ids", "_is_quoted_span", "norm"}
REGEX = {"search", "match", "fullmatch", "findall", "finditer", "sub", "subn", "split", "compile"}
STRING = {"startswith", "endswith", "find", "rfind", "index", "count", "casefold", "lower", "upper"}
SQL = re.compile(r"(?i)(?<![\w.])(?:\w+\.)?text\s*(?:=|<>|!=|\blike\b|\bglob\b)\s*[?:'\w]|\binstr\(\s*(?:\w+\.)?text\b")


def words_of(node):
    """Is this expression the text of something said, as far as its spelling tells?"""
    if isinstance(node, ast.Subscript):
        if isinstance(node.slice, ast.Constant) and node.slice.value in BODY_KEYS:
            return True
        return isinstance(node.slice, ast.Slice) and words_of(node.value)
    if isinstance(node, ast.Name):
        return node.id in BODY_NAMES
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        if node.func.attr == "get" and node.args and isinstance(node.args[0], ast.Constant):
            return node.args[0].value in BODY_KEYS
        if node.func.attr in ("strip", "lower", "casefold", "upper", "split"):
            return words_of(node.func.value)
    return False


def readings(trees):
    """"file:function" -> how often it does each kind of looking. `trees`: file name -> parsed module."""
    patterns = {t.id for tree in trees.values() for n in ast.walk(tree) if isinstance(n, ast.Assign) and isinstance(n.value, ast.Call)
                and isinstance(n.value.func, ast.Attribute) and n.value.func.attr == "compile" for t in n.targets if isinstance(t, ast.Name)}
    found = {}

    def look(file, node):
        if isinstance(node, ast.Call):
            fn = node.func
            name = fn.id if isinstance(fn, ast.Name) else getattr(fn, "attr", None)
            base = getattr(fn, "value", None)
            base = getattr(base, "id", getattr(base, "attr", None))
            if name in JUDGES:
                yield f"call:{name}"
            if name in REGEX and (base == "re" or base in patterns):
                yield f"{base}.{name}"
            elif isinstance(fn, ast.Attribute) and name in STRING and words_of(fn.value):
                yield f"str.{name}"
        elif isinstance(node, ast.Compare) and any(isinstance(o, (ast.Eq, ast.NotEq, ast.In, ast.NotIn)) for o in node.ops):
            if any(map(words_of, (node.left, *node.comparators))):
                yield "compare"
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and SQL.search(node.value):
            yield "sql"
        elif file == "look_back.py" and isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Slice) and words_of(node.value):
            yield "cut"

    def walk(file, node, where):
        for child in ast.iter_child_nodes(node):
            for hit in look(file, child):
                found.setdefault(f"{file}:{where or '<module>'}", Counter())[hit] += 1
            named = isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            walk(file, child, (f"{where}.{child.name}" if where else child.name) if named else where)

    for file, tree in trees.items():
        walk(file, tree, "")
    return {where: " ".join(f"{hit}*{n}" for hit, n in sorted(hits.items())) for where, hits in found.items()}


def listed():
    out = {}
    for line in INVENTORY.strip().splitlines():
        purpose, where, hits = line.split(maxsplit=2)
        out[where] = (purpose, hits)
    return out


class Inventory(unittest.TestCase):
    folder = Path(__file__).resolve().parent

    def sources(self):
        return {p.name: ast.parse(p.read_text()) for p in sorted(self.folder.glob("*.py")) if not p.name.startswith("test_") and p.name not in NOT_ABOUT_WORDS}

    def test_every_reading_of_words_is_listed_and_nothing_else(self):
        found = readings(self.sources())
        expected = {where: hits for where, (_, hits) in listed().items()}
        self.assertEqual(sorted(found.keys() - expected.keys()), [], "a new reading of words: decide what it may change, then list it")
        self.assertEqual(sorted(expected.keys() - found.keys()), [], "listed but no longer there: take it off the list")
        self.assertEqual(found, expected)

    def test_the_files_left_out_read_no_message(self):
        for name in NOT_ABOUT_WORDS:
            self.assertNotRegex((self.folder / name).read_text(), r"(?i)\b(FROM|JOIN|UPDATE|INTO) messages\b", name)

    def test_showing_and_searching_stay_apart_in_look_back(self):
        for where, (purpose, hits) in listed().items():
            if where.startswith("look_back.py:") and purpose == "display":
                self.assertEqual(re.sub(r"\*\d+", "", hits), "cut", where)
            if where.startswith("look_back.py:") and purpose == "search":
                self.assertIn("call:norm", hits, where)

    def test_the_scanner_sees_what_it_is_for(self):
        sample = ast.parse("import re\nGO = re.compile('go')\ndef f(m):\n    return GO.search(m['text']) or m['text'] == 'x' or m.get('quote').startswith('y')\n"
                           "def g(text):\n    return _mentioned_task_ids(text), 'go' in text\n")
        self.assertEqual(readings({"s.py": sample}), {"s.py:<module>": "re.compile*1", "s.py:f": "GO.search*1 compare*1 str.startswith*1",
                                                      "s.py:g": "call:_mentioned_task_ids*1 compare*1"})


if __name__ == "__main__":
    unittest.main()
