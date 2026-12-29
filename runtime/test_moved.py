"""A task that was moved to another conversation of its assistant. All words and names are made up.

What the user says about it is asked about in every conversation it is or was in; a move grants nothing."""

from contextlib import closing
import threading
import unittest

from store import Refused
from test_chat import ChatCase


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


if __name__ == "__main__":
    unittest.main()
