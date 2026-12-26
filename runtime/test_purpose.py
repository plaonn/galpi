"""What a branch is told about where it hangs now, and the optional purpose of a branch. Made-up words only."""

from contextlib import closing
import json

from chat import WHOLE, written
from test_chat import ChatCase


class Branching(ChatCase):
    """Branches made the ways a user and an assistant make them."""

    def said(self, chat, text="말"):
        self.c.say(chat, text)
        return self.c.show(chat)["messages"][-1]["id"]

    def from_words(self, chat, title, who="elm"):
        return self.c.open(who, title, message=self.said(chat, f"{title} 얘기를 따로 하자"))["id"]

    def below(self, parent, title, who="elm"):
        return self.c.start(who, f"{title} 시작", title=title, parent=parent)["id"]

    def go(self, child, to):
        at = self.c.show(child)["chat"]
        self.c.move(child, to, at["parent"], at["move"])

    def back(self, child):
        self.c.move_back(child, self.c.show(child)["chat"]["move"])

    def put_away(self, chat):
        """By the user, over whatever still waits in it."""
        words = [m["id"] for m in self.c.show(chat)["messages"] if m["from"] == "user"]
        self.c.change("user", chat, archived=True, anyway=True, unanswered=words)

    def read(self, chat, who="elm", **more):
        return self.c.read(chat, me=who, **more)

    def above(self, chat, who="elm"):
        return [(a["chat"], a["title"], a.get("archived", False)) for a in self.read(chat, who).get("above", [])]

    def raw(self, sql, *args):
        with closing(self.s._connect()) as db:
            db.execute(sql, args)


class Lineage(Branching):
    def test_every_way_a_branch_begins_says_what_it_hangs_under(self):
        garden = self.from_words("H-1", "마당 가꾸기")  # right below the base conversation
        self.assertNotIn("above", self.read(garden))
        forked = self.from_words(garden, "화분 고르기")  # from a message of the branch above
        started = self.below(garden, "흙 배합")  # started under a branch without a message
        moved = self.from_words("H-1", "물 주기")
        self.go(moved, garden)
        grandchild = self.from_words(forked, "받침 색")
        for child in (forked, started, moved):
            self.assertEqual(self.above(child), [(garden, "마당 가꾸기", False)], child)
        self.assertEqual(self.above(grandchild), [(forked, "화분 고르기", False), (garden, "마당 가꾸기", False)])
        # What was told before stays as it was.
        self.assertEqual(self.read(started)["below"], {"chat": garden, "title": "마당 가꾸기"})
        self.assertNotIn("below", self.read(forked))
        self.assertIn("moved", self.read(moved))

    def test_it_follows_moves_and_taking_them_back_with_everything_below(self):
        garden, kitchen = self.from_words("H-1", "마당"), self.from_words("H-1", "부엌")
        pots = self.below(garden, "화분")
        colour = self.below(pots, "색")
        self.go(pots, kitchen)
        self.assertEqual(self.above(pots), [(kitchen, "부엌", False)])
        self.assertEqual(self.above(colour), [(pots, "화분", False), (kitchen, "부엌", False)])
        self.back(pots)
        self.assertEqual(self.above(colour), [(pots, "화분", False), (garden, "마당", False)])
        self.go(pots, "H-1")  # right below the base conversation there is nothing to say
        self.assertNotIn("above", self.read(pots))
        self.assertEqual(self.above(colour), [(pots, "화분", False)])

    def test_one_put_away_is_passed_on_marked(self):
        garden = self.from_words("H-1", "마당")
        pots = self.below(garden, "화분")
        colour = self.below(pots, "색")
        self.put_away(pots)
        self.assertEqual(self.above(colour), [(pots, "화분", True), (garden, "마당", False)])

    def test_it_stops_at_another_assistants_conversation_and_does_not_step_over_it(self):
        garden = self.from_words("H-1", "마당")
        pots = self.below(garden, "화분")
        colour = self.below(pots, "색")
        size = self.below(colour, "크기")
        self.raw("UPDATE chats SET who='oak' WHERE id=?", int(pots[2:]))
        self.assertEqual(self.above(size), [(colour, "색", False)])
        self.assertNotIn("above", self.read(colour))

    def test_a_circle_in_the_records_ends(self):
        garden = self.from_words("H-1", "마당")
        pots = self.below(garden, "화분")
        self.raw("UPDATE chats SET parent=? WHERE id=?", int(pots[2:]), int(garden[2:]))
        self.assertEqual(self.above(pots), [(garden, "마당", False)])
        self.assertEqual(self.above(garden), [(pots, "화분", False)])

    def test_it_is_not_said_with_earlier_talk_or_on_the_screen(self):
        garden = self.from_words("H-1", "마당")
        pots = self.below(garden, "화분")
        first = self.c.show(pots)["messages"][0]["id"]
        self.assertNotIn("above", self.read(pots, before=first + 1))
        self.assertNotIn("above", self.c.read(pots))
        self.assertNotIn("above", self.c.show(pots))

    def test_a_very_deep_line_is_cut_from_the_far_end_and_counted(self):
        chain = [self.from_words("H-1", "첫 갈래")]
        for i in range(1, 260):
            chain.append(self.below(chain[-1], f"깊은 갈래 {i} " + "가" * 40))
        leaf = self.read(chain[-1])
        above = leaf["above"]
        self.assertEqual([a["chat"] for a in above], chain[-2:-2 - len(above):-1])  # the nearest ones, in order, without a gap
        self.assertEqual(leaf["above_omitted"], len(chain) - 1 - len(above))
        self.assertGreater(leaf["above_omitted"], 0)
        added = {k: leaf[k] for k in ("above", "above_omitted")}
        self.assertLessEqual(written(added), WHOLE)
        self.assertGreater(written(added) + written(above[-1]) + 2, WHOLE)  # nothing is dropped that would still have fitted
        short = self.read(chain[10])
        self.assertEqual(len(short["above"]), 10)
        self.assertNotIn("above_omitted", short)
