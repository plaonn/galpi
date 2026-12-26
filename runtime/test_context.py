"""What a branch is told about the words its first message answered: how much is left out, and how to read the rest. Made-up words only."""

from contextlib import closing

from chat import BRIEF, NEAR, PAGE, PIECE, WHOLE
from test_chat import ChatCase

NOT_THERE = "^이 갈래가 시작된 답장 체인에 없는 메시지입니다.$"


class Context(ChatCase):
    def msg(self, text, parent=None, chat="H-1"):
        self.c.say(chat, text, reply_to=parent)
        return self.last(chat)

    def answer(self, ids, text, chat="H-1"):
        self.c.reply("elm", chat, ids, text, "answered")
        return self.last(chat)

    def last(self, chat):
        return self.c.show(chat)["messages"][-1]["id"]

    def chain(self, n, text="말 {}"):
        """n messages, each a reply to the one before. The first is the oldest."""
        ids = []
        for i in range(1, n + 1):
            ids.append(self.msg(text.format(i), ids[-1] if ids else None))
        return ids

    def branch(self, message, title="갈래"):
        return self.c.open("elm", title, message=message)["id"]

    def go(self, child, to):
        at = self.c.show(child)["chat"]
        self.c.move(child, to, at["parent"], at["move"])

    def back(self, child):
        self.c.move_back(child, self.c.show(child)["chat"]["move"])

    def read(self, chat, **more):
        return self.c.read(chat, me="elm", **more)

    def pages(self, chat):
        out = [self.c.context("elm", chat)]
        while "cursor" in out[-1]:
            out.append(self.c.context("elm", chat, out[-1]["cursor"]))
        return out

    def still(self, call, *args, **more):
        """The answer, or the refusal, and nothing in the file changed by it."""
        before = self.rows()
        try:
            return call(*args, **more)
        finally:
            self.assertEqual(self.rows(), before)

    # what comes along unasked

    def test_a_short_chain_comes_as_before_and_a_longer_one_says_what_is_missing(self):
        ids = self.chain(6)
        read = self.read(self.branch(ids[-1]))
        self.assertEqual([(p["id"], p["text"]) for p in read["started_from"]["ancestors"]], [(ids[n - 1], f"말 {n}") for n in (5, 4, 3, 2, 1)])
        self.assertEqual(set(read["started_from"]), {"chat", "id", "from", "text", "at", "reply_to", "ancestors"})  # five and all of them: nothing to add
        self.assertNotIn("origin", read)
        ids.append(self.msg("말 7", ids[-1]))
        start = self.read(self.branch(ids[-1]))["started_from"]
        self.assertEqual([p["id"] for p in start["ancestors"]], ids[-2:-7:-1])
        self.assertEqual({k: v for k, v in start["chain"].items() if k != "next"}, {"total": 6, "shown": 5, "cut": True, "texts_cut": 0, "chars": 18, "chars_shown": 15})
        self.assertIn("read_context", start["chain"]["next"])

    def test_a_text_that_goes_on_is_told_apart_from_a_message_that_is_missing(self):
        long = self.msg("가" * BRIEF + "끝에 적은 합의")
        exact = self.msg("나" * BRIEF, long)
        start = self.read(self.branch(self.msg("갈라질 말", exact)))["started_from"]
        self.assertEqual([(p["id"], len(p["text"]), p.get("cut")) for p in start["ancestors"]], [(exact, BRIEF, None), (long, BRIEF, True)])
        self.assertEqual({k: v for k, v in start["chain"].items() if k != "next"},
                         {"total": 2, "shown": 2, "cut": False, "texts_cut": 1, "chars": 2 * BRIEF + 8, "chars_shown": 2 * BRIEF})

    def test_replies_within_a_conversation_and_the_screen_stay_as_they_were(self):
        ids = self.chain(8)
        child = self.branch(ids[-1])
        waiting = self.read("H-1")["waiting"][-1]
        self.assertEqual((len(waiting["ancestors"]), "chain" in waiting), (NEAR, False))
        shown = self.c.show(child)
        self.assertEqual((len(shown["start"]["ancestors"]), "chain" in shown["start"], "origin" in shown), (NEAR, False, False))

    # what was said since, and where it first started

    def test_what_was_said_since_is_only_counted(self):
        a = self.msg("처음 정한 것")
        b = self.answer([a], "그렇게 할까요")
        child = self.branch(b)
        self.assertNotIn("origin", self.read(child))
        self.answer([self.msg("아니 바꾸자 비밀번복", b)], "바꿨어요 비밀번복")
        self.c.start("elm", "딴 이야기", parent="H-1")  # a line of the program is nothing that was said
        self.msg("갈래 안의 말", chat=child)
        read = self.read(child)
        self.assertEqual({k: v for k, v in read["origin"].items() if k != "next"}, {"chat": "H-1", "message": b, "later": 2})
        self.assertNotIn("비밀번복", str(read))
        self.assertEqual([p["id"] for p in read["started_from"]["ancestors"]], [a])
        self.assertNotIn("origin", self.read(child, before=1 << 40))  # not again with what was said earlier
        out = self.c.context("elm", child)
        self.assertEqual((out["later"], "비밀번복" in str(out)), (2, False))

    def test_moved_it_keeps_where_it_first_started_apart_from_where_it_is(self):
        ids = self.chain(8)
        child, other, third = self.branch(ids[-1]), self.c.open("elm", "새 자리")["id"], self.c.open("elm", "또 다른 자리")["id"]
        self.msg("새 자리의 비밀", chat=other)
        before, pages = self.read(child), self.pages(child)
        self.go(child, other)
        moved = self.read(child)
        start, origin = moved["started_from"], moved["origin"]
        self.assertEqual((start["chat"], start["from"], "ancestors" in start, "chain" in start), (other, "system", False, False))
        self.assertEqual(moved["moved"]["first_started_from"], {"chat": "H-1", "message": ids[-1]})
        self.assertEqual((origin["chat"], origin["message"], origin["later"]), ("H-1", ids[-1], 0))
        self.assertEqual((origin["ancestors"], origin["chain"]), (before["started_from"]["ancestors"], before["started_from"]["chain"]))
        self.assertNotIn("새 자리의 비밀", str(moved) + str(self.pages(child)))
        self.assertEqual(self.pages(child), pages)
        self.go(child, third)
        self.assertEqual((self.read(child)["origin"], self.pages(child)), (origin, pages))
        self.go(child, "H-1")  # below the first one again, but by a move: it hangs on that message now
        again = self.read(child)
        self.assertEqual((again["started_from"]["chat"], again["started_from"]["from"], again["origin"], self.pages(child)), ("H-1", "system", origin, pages))

    def test_a_move_taken_back_leaves_it_as_it_was(self):
        child, other = self.branch(self.chain(7)[-1]), self.c.open("elm", "새 자리")["id"]
        before = self.read(child)
        self.go(child, other)
        self.back(child)
        self.assertEqual(self.read(child), before)

    def test_a_branch_of_a_branch_gets_nothing_from_further_up(self):
        top = self.chain(3, "맨 위 비밀 {}")
        middle = self.branch(top[-1], "가운데")
        a = self.msg("가운데 말", chat=middle)
        b = self.msg("가운데 답", a, middle)
        deep = self.branch(b, "아래")
        read, out = self.read(deep), self.c.context("elm", deep)
        self.assertEqual(([p["id"] for p in read["started_from"]["ancestors"]], [m["id"] for m in out["messages"]], out["total"]), ([a], [a], 1))
        self.assertNotIn("맨 위 비밀", str(read) + str(out))
        self.refused(NOT_THERE, self.c.context, "elm", deep, message=top[0])

    # asked for

    def test_forty_come_page_by_page_each_once_down_to_the_first(self):
        ids = self.chain(41)
        child = self.branch(ids[-1])
        chain = self.read(child)["started_from"]["chain"]
        self.assertEqual((chain["total"], chain["shown"], chain["cut"]), (40, 5, True))
        pages = self.still(self.pages, child)
        self.assertEqual([(p["total"], p["shown"], p["left"], p.get("stopped_at")) for p in pages], [(40, 10, 30, "count"), (40, 10, 20, "count"), (40, 10, 10, "count"), (40, 10, 0, None)])
        self.assertEqual([m["id"] for p in pages for m in p["messages"]], ids[-2::-1])
        oldest = pages[-1]["messages"][-1]
        self.assertEqual((oldest["text"], "reply_to" in oldest, pages[0]["messages"][0]["reply_to"]), ("말 1", False, [ids[-3]]))
        self.assertEqual(self.c.context("elm", child, ids[0])["messages"], [])  # after the last there is nothing more

    def test_no_page_is_larger_than_it_may_be_and_one_can_be_read_in_full(self):
        words = "다" * (PIECE + 500) + "마지막 합의"
        long = self.msg(words)
        ids = [long]
        for n in (PIECE, PIECE + 1, 19_990, 1500, PIECE, 700):
            ids.append(self.msg("라" * n, ids[-1]))
        child = self.branch(self.msg("갈라질 말", ids[-1]))
        pages = self.pages(child)
        self.assertEqual([m["id"] for p in pages for m in p["messages"]], ids[::-1])
        self.assertEqual([(p["shown"], p["left"], p["texts_cut"], p.get("stopped_at")) for p in pages], [(4, 3, 1, "chars"), (3, 0, 2, None)])
        for p in pages:
            self.assertLessEqual(len(p["messages"]), PAGE)
            self.assertLessEqual(sum(len(m["text"]) for m in p["messages"]), WHOLE)
        got = {m["id"]: m for p in pages for m in p["messages"]}
        self.assertEqual((len(got[long]["text"]), got[long]["cut"], got[long]["chars"]), (PIECE, True, len(words)))
        self.assertNotIn("cut", got[ids[1]])  # exactly as long as a piece
        one = self.still(self.c.context, "elm", child, message=long)["message"]
        self.assertEqual((one["id"], one["text"], "cut" in one), (long, words, False))
        self.assertEqual(len(self.c.context("elm", child, message=ids[3])["message"]["text"]), 19_990)

    def test_exactly_the_most_of_a_page_fits(self):
        ids = []
        for n in range(4):
            ids.append(self.msg("마" * PIECE, ids[-1] if ids else None))
        page = self.c.context("elm", self.branch(self.msg("갈라질 말", ids[-1])))
        self.assertEqual((page["shown"], page["left"], sum(len(m["text"]) for m in page["messages"])), (4, 0, WHOLE))

    def test_several_parents_keep_their_order_and_a_shared_one_comes_once(self):
        root = self.msg("뿌리")
        users = [self.msg(f"부모 {n}", root) for n in range(7)]
        joined = self.answer(users[::-1], "모두 답함")
        child = self.branch(joined)
        start = self.read(child)["started_from"]
        self.assertEqual((start["reply_to"], [p["id"] for p in start["ancestors"]], start["chain"]["total"]), (users[::-1], users[::-1][:5], 8))
        out = self.c.context("elm", child)
        self.assertEqual([m["id"] for m in out["messages"]], [*users[::-1], root])
        self.assertEqual([m.get("reply_to") for m in out["messages"]], [[root]] * 7 + [None])
        self.assertEqual(self.c.context("elm", child, message=joined)["message"]["reply_to"], users[::-1])

    def test_a_page_can_be_gone_on_with_after_things_changed(self):
        ids = self.chain(25)
        child, other = self.branch(ids[-1]), self.c.open("elm", "새 자리")["id"]
        first, second = self.pages(child)[:2]
        self.msg("그 뒤의 말", ids[-1])
        self.go(child, other)
        self.c.change("user", child, archived=True)
        again = self.still(self.c.context, "elm", child, first["cursor"])
        self.assertEqual((again.pop("later"), second.pop("later")), (1, 0))
        self.assertEqual(again, second)

    # what it must not do

    def test_nothing_beside_after_or_outside_the_chain_can_be_read(self):
        a = self.msg("하나")
        b = self.answer([a], "둘")
        c = self.msg("셋", b)
        sibling = self.msg("비밀 형제", b)
        after = self.answer([c], "비밀 후속")
        unlinked = self.msg("비밀 관계 없는 말")
        side = self.c.start("elm", "비밀 다른 대화", parent="H-1")["id"]
        system, foreign = self.last("H-1"), self.last(side)
        _, lark = self.say("비밀 다른 비서", "lark")
        child = self.branch(c)
        inside = self.msg("비밀 갈래 안의 말", chat=child)
        self.assertEqual([m["id"] for m in self.still(self.pages, child)[0]["messages"]], [b, a])
        self.assertNotIn("비밀", str(self.pages(child)))
        for ident in (sibling, after, unlinked, system, foreign, lark, inside, 123456, 0, -1, 1 << 70):
            with self.subTest(ident):
                self.still(self.refused, NOT_THERE, self.c.context, "elm", child, message=ident)
                self.still(self.refused, NOT_THERE, self.c.context, "elm", child, cursor=ident)
        self.refused(NOT_THERE, self.c.context, "elm", child, cursor=c)  # where it started is not one of what that answered
        for ident in ("1", True, 1.0, [a]):
            self.still(self.refused, "번호를 확인", self.c.context, "elm", child, message=ident)
            self.still(self.refused, "번호를 확인", self.c.context, "elm", child, cursor=ident)
        self.refused("함께 쓸 수 없습니다", self.c.context, "elm", child, b, a)
        for ref in ("H-999", "T-1", "1", ""):
            self.still(self.refused, "없는 기록|형식의 ID", self.c.context, "elm", ref)

    def test_it_is_only_for_the_assistant_whose_branch_it_is(self):
        ids = self.chain(7, "비밀 {}")
        child = self.branch(ids[-1])
        self.msg("뒤의 말")
        for more in ({}, {"cursor": ids[2]}, {"message": ids[0]}):
            self.still(self.refused, "^이 대화는 elm의 대화입니다.$", self.c.context, "lark", child, **more)
        read = self.c.read(child, me="lark")
        self.assertEqual(("origin" in read, {"chain", "ancestors", "reply_to"} & set(read["started_from"])), (False, set()))
        with closing(self.s._connect()) as db:  # given to another one, what the one before talked about stays behind
            db.execute("UPDATE chats SET who='lark',parent=? WHERE id=?", (int(self.home["lark"][2:]), int(child[2:])))
        self.refused("lark의 대화", self.c.context, "elm", child, ids[2])
        out = self.still(self.c.context, "lark", child)
        self.assertEqual((out["total"], out["messages"], "origin" in out, "비밀" in str(out)), (0, [], False, False))
        self.refused(NOT_THERE, self.c.context, "lark", child, message=ids[0])
        self.assertNotIn("origin", self.c.read(child, me="lark"))

    def test_one_that_started_from_no_words_has_an_empty_chain(self):
        begun = self.c.start("elm", "첫말", parent="H-1")["id"]
        for ref in ("H-1", self.c.open("elm", "빈 갈래")["id"], begun):
            out = self.still(self.c.context, "elm", ref)
            self.assertEqual((out["total"], out["shown"], out["left"], out["messages"]), (0, 0, 0, []))
        self.assertNotIn("origin", self.read(begun))
        self.msg("그 뒤의 말")
        self.assertEqual(self.read(begun)["origin"]["later"], 1)

    def test_reading_leaves_words_unread_and_waiting(self):
        ids = self.chain(7)
        child = self.branch(ids[-1])
        self.msg("갈래의 새 말", chat=child)
        self.still(self.pages, child), self.still(self.c.context, "elm", child, message=ids[0])
        for chat in ("H-1", child):
            self.assertEqual({(m["read"], m["waiting"]) for m in self.c.show(chat)["messages"]}, {(False, True)})
        self.assertEqual({w["chat"]: w["messages"] for w in self.c.waiting("elm")}, {"H-1": 7, child: 1})
