"""A pinned branch: what the pin changes and what it leaves alone. All names are made up."""

import unittest

from chat import PINNED
from store import USER, Refused
from test_chat import ChatCase


class Pins(ChatCase):
    def setUp(self):
        super().setUp()
        self.branch = self.c.open("elm", "여행")["id"]

    def row(self):
        return next(c for c in self.c.state()["chats"] if c["id"] == self.branch)

    def test_it_changes_nothing_but_the_pin(self):
        before = self.row()
        self.assertNotIn("pinned", before)
        for _ in range(2):  # again is the same
            self.c.pin(self.branch, True)
        self.assertEqual(self.row(), before | {"pinned": True})
        self.c.pin(self.branch, False)
        self.assertEqual(self.row(), before)

    def test_its_assistant_cannot_put_it_away_and_the_user_can(self):
        self.c.pin(self.branch, True)
        read = self.c.read(self.branch, me="elm")["archive"]
        self.assertEqual((read["ok"], read["blockers"]), (False, [{"why": PINNED}]))
        with self.assertRaisesRegex(Refused, PINNED):
            self.c.change("elm", self.branch, archived=True)
        self.assertFalse(self.row()["archived"])
        self.c.change(USER, self.branch, archived=True)
        self.assertEqual((self.row()["archived"], self.row()["pinned"]), (True, True))  # what happens to the pin then is not decided: it is kept
        self.c.change(USER, self.branch, archived=False)
        self.assertTrue(self.row()["pinned"])

    def test_the_base_conversation_has_no_pin(self):
        with self.assertRaisesRegex(Refused, "기본 대화"):
            self.c.pin(self.home["elm"], True)


if __name__ == "__main__":
    unittest.main()
