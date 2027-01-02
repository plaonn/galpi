from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

from chat import Chats
from hooks import Hooks
from store import Refused
from test_chat import ChatCase


class Siblings(ChatCase):
    def setUp(self):
        super().setUp()
        self.h = self.home["elm"]
        self.a, self.b, self.z = [self.c.open("elm", title)["id"] for title in ("앞", "중간", "끝")]

    def ids(self, parent=None):
        return [r["id"] for r in self.c.state()["chats"] if r["parent"] == (parent or self.h)]

    def token(self, parent=None):
        return self.c.state()["sibling_order"][parent or self.h]["seen"]

    def order(self, ref, action, parent=None):
        p = parent or self.h
        return self.c.reorder(ref, p, self.token(p), action)["changed"]

    def test_creation_order_despite_activity_and_no_conversation_changes(self):
        a, b, z = self.a, self.b, self.z
        self.say("새 질문", chat=b)
        self.assertEqual(self.ids(), [a, b, z])
        hooks = Hooks(self.s, "https://x.example")
        before_news = hooks._news("elm")
        before = self.c.state()
        self.assertFalse(self.order(a, "up"))
        self.assertFalse(self.order(a, "top"))
        self.assertFalse(self.order(z, "down"))
        self.assertFalse(self.order(a, "reset"))
        self.assertTrue(self.order(z, "top"))
        self.assertEqual(self.ids(), [z, a, b])
        self.assertTrue(self.order(a, "down"))
        self.assertEqual(self.ids(), [z, b, a])
        self.assertTrue(self.order(b, "up"))
        self.assertEqual(self.ids(), [b, z, a])
        after = self.c.state()
        self.assertEqual(hooks._news("elm"), before_news)
        self.assertCountEqual(after["chats"], before["chats"])
        for k in ("mine", "stalled", "moving", "own", "others", "done"):
            self.assertEqual(after[k], before[k])
        fourth = self.c.open("elm", "새 갈래")["id"]
        self.assertEqual(self.ids(), [b, z, a, fourth])
        self.assertTrue(self.order(a, "reset"))
        self.assertFalse(self.order(a, "reset"))
        self.assertEqual(self.ids(), [a, b, z, fourth])

    def test_archived_slot_is_reserved_and_cannot_be_selected(self):
        self.order(self.z, "top")
        seen = self.token()
        self.c.change("user", self.a, archived=True)
        self.refused("바뀌", self.c.reorder, self.b, self.h, seen, "up")
        self.refused("보관", self.order, self.a, "top")
        self.order(self.b, "up")
        self.c.change("user", self.a, archived=False)
        self.assertEqual(self.ids(), [self.b, self.a, self.z])

    def test_completed_slot_and_stale_order_menu(self):
        self.order(self.z, "top")
        seen = self.token()
        done = self.c.set_completion("user", self.a, True, 0)
        self.refused("바뀌", self.c.reorder, self.b, self.h, seen, "up")
        self.refused("완료", self.order, self.a, "top")
        self.order(self.b, "up")
        self.c.set_completion("user", self.a, False, done["version"])
        self.assertEqual(self.ids(), [self.b, self.a, self.z])

    def test_move_and_undo_invalidates_both_old_menus_and_keeps_anchor(self):
        _, m = self.say("갈림길")
        side = self.c.open("elm", "갈래", message=m)["id"]
        self.order(side, "top")
        seen = self.token()
        move = self.c.move(side, self.b, self.h, 0)
        self.refused("위치", self.c.reorder, side, self.h, seen, "down")
        self.assertEqual(self.ids(self.b), [side])
        self.assertEqual(self.ids(), [self.a, self.b, self.z])
        self.c.move_back(side, move["move"])
        self.refused("바뀌", self.c.reorder, side, self.h, seen, "down")
        self.assertEqual(self.ids(), [side, self.a, self.b, self.z])
        self.assertEqual(self.c.read(side)["started_from"]["id"], m)

    def test_parent_changes_invalidate_stale_menu_and_keep_other_parents_separate(self):
        c1 = self.c.start("elm", "하위1", title="하위1", parent=self.a)["id"]
        c2 = self.c.start("elm", "하위2", title="하위2", parent=self.a)["id"]
        seen_parent = self.token(self.a)
        moved = self.c.move(self.a, self.b, self.h, 0)
        self.refused("바뀌", self.c.reorder, c2, self.a, seen_parent, "up")
        self.assertEqual(self.ids(self.a), [c1, c2])
        self.c.move_back(self.a, moved["move"])
        self.refused("바뀌", self.c.reorder, c2, self.a, seen_parent, "up")
        seen_before_archive = self.token(self.a)
        self.c.change("user", self.a, archived=True)
        self.refused("바뀌", self.c.reorder, c2, self.a, seen_before_archive, "up")
        self.assertTrue(self.order(c2, "up", self.a))
        self.assertEqual(self.ids(self.a), [c2, c1])
        self.assertEqual(self.ids(self.h), [self.a, self.b, self.z])

    def test_stale_membership_replay_bad_actions_deregistered_and_parents(self):
        seen = self.token()
        self.c.open("elm", "마지막")
        self.refused("바뀌", self.c.reorder, self.a, self.h, seen, "down")
        seen = self.token()
        self.order(self.b, "up")
        self.order(self.b, "down")
        self.refused("바뀌", self.c.reorder, self.b, self.h, seen, "up")
        before = self.rows()
        for ref, parent, action in [(self.h, self.h, "top"), (self.b, self.home["lark"], "top"), (self.a, self.h, "drag"), (self.a, self.h, "")]:
            with self.assertRaises(Refused):
                self.c.reorder(ref, parent, self.token(), action)
        self.assertEqual(before, self.rows())
        self.names.remove("elm")
        self.refused("등록", self.c.reorder, self.b, self.h, self.token(), "up")

    def test_old_db_without_sibling_order_table_upgrades_cleanly(self):
        with closing(self.s._connect()) as db:
            db.execute("DROP TABLE sibling_order")
            db.commit()
        upgraded = Chats(self.s)
        self.assertEqual([r["id"] for r in upgraded.state()["chats"] if r["parent"] == self.h], [self.a, self.b, self.z])
        seen = upgraded.state()["sibling_order"][self.h]["seen"]
        self.assertTrue(upgraded.reorder(self.z, self.h, seen, "top")["changed"])
        self.assertEqual([r["id"] for r in upgraded.state()["chats"] if r["parent"] == self.h], [self.z, self.a, self.b])

    def test_only_one_of_two_relative_commands_wins(self):
        seen = self.token()
        def change(action):
            try:
                return self.c.reorder(self.b, self.h, seen, action)["changed"]
            except Refused:
                return False
        with ThreadPoolExecutor(2) as pool:
            self.assertCountEqual(list(pool.map(change, ("up", "down"))), [True, False])
        self.assertIn(self.ids(), [[self.b, self.a, self.z], [self.a, self.z, self.b]])
