"""The files' journal and how the records are kept level with it: interrupted writes, writers at once, an older database put back, and a
journal that cannot be trusted. Made-up data only."""

from contextlib import closing
import hashlib
from pathlib import Path
import shutil
import sqlite3
import tempfile
import threading
import unittest
from unittest import mock

from chat import Chats
import files
from journal import Broken, Journal
from store import Refused, Store


class Level(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.now_as = {"elm": "elm, first", "lark": "lark, first"}
        self.c = self.opened()
        self.chat = {x["who"]: x["id"] for x in self.c.state()["chats"]}["elm"]

    def opened(self):
        c = Chats(Store(self.root / "handoff.sqlite3", lambda: {"elm", "lark"}), lambda who: self.now_as.get(who))
        self.addCleanup(c.s.close)
        c.tidy()
        return c

    def sent(self, name="a.txt", data=b"words"):
        held = self.c.reserve(self.chat, name, len(data))
        self.c.part_path(held["stored"]).write_bytes(data)
        ref = self.c.stage(held)["id"]
        self.c.say(self.chat, "함께", files=[ref])
        return ref

    def kinds(self):
        return [(e["kind"], e["who"]) for e in self.c.journal.read().events]

    def rows(self, sql):
        return self.c.s._look(lambda db, now: [tuple(r) for r in db.execute(sql)])

    def readers(self, c, at=0):
        return c.show(self.chat)["messages"][at]["files"][0].get("readers")

    def test_each_change_is_one_line_in_order_and_nothing_of_the_file_is_there(self):
        ref = self.sent("비밀-이름.txt", "비밀-본문".encode())
        self.c.share(ref, "lark", True)
        self.c.share(ref, "lark", True)  # nothing changes, nothing is written
        self.c.share(ref, "lark", False)
        self.c.share(ref, "lark", False)
        self.c.delete(ref)
        self.c.delete(ref)
        self.assertEqual(self.kinds(), [("grant", "elm"), ("grant", "lark"), ("revoke", "lark"), ("delete", "")])
        self.assertEqual(self.rows("SELECT * FROM file_events"), [])
        written = self.c.journal.events_at.read_bytes()
        for trace in ("비밀".encode(), b"a.txt", hashlib.sha256("비밀-본문".encode()).hexdigest().encode(), "F-1".encode()):
            self.assertNotIn(trace, written)
        self.assertEqual({p.stat().st_mode & 0o777 for p in self.c.journal.folder.iterdir()}, {0o600})
        self.assertEqual(self.c.journal.folder.stat().st_mode & 0o777, 0o700)

    def test_a_deletion_stopped_before_or_after_its_line_is_written_is_written_once(self):
        for n, patch in enumerate((mock.patch.object(Journal, "append", side_effect=OSError(28, "full")),
                                   mock.patch.object(files, "replay", side_effect=sqlite3.OperationalError("disk is full")))):
            with self.subTest(stopped=("before", "after")[n]):
                ref = self.sent(f"{n}.txt")
                with patch, self.assertRaisesRegex(Refused, "다 마치지 못했습니다"):
                    self.c.delete(ref)
                self.assertEqual(len(self.rows("SELECT * FROM file_events")), 1)
                self.c = self.opened()  # the next start
                self.assertEqual((self.rows("SELECT * FROM file_events"), [k for k, _ in self.kinds()].count("delete")), ([], n + 1))
                self.assertEqual(self.c.show(self.chat)["messages"][-1]["files"][0].get("unfinished"), None)

    def test_a_taking_back_that_cannot_be_written_down_is_said_and_written_later(self):
        ref = self.sent()
        with mock.patch.object(Journal, "append", side_effect=OSError(28, "full")), self.assertRaisesRegex(Refused, "기록을 남기지 못했습니다"):
            self.c.share(ref, "elm", False)
        self.assertEqual(self.readers(self.c), [])  # done here all the same
        self.c.tidy()
        self.assertEqual(self.kinds()[-1], ("revoke", "elm"))

    def test_a_line_half_written_when_the_power_went_is_dropped(self):
        ref = self.sent()
        with open(self.c.journal.events_at, "ab") as events:
            events.write(b'[2,"half' + b"x" * 500)  # longer than the line that will take its place
        self.c = self.opened()
        self.assertEqual((self.c.trusted, self.kinds()), (True, [("grant", "elm")]))
        self.c.share(ref, "lark", True)
        self.assertEqual(self.kinds(), [("grant", "elm"), ("grant", "lark")])
        self.assertTrue(self.c.journal.events_at.read_bytes().endswith(b'"]\n'))  # nothing is left after the last line

    def test_writers_at_once_leave_the_journal_saying_what_the_records_say(self):
        refs = [self.sent(f"{i}.txt") for i in range(3)]
        errors = []

        def toggle(c, ref):
            try:
                for i in range(25):
                    c.share(ref, "lark", i % 2 == 0 or i == 24 and ref == refs[0])
            except Exception as e:  # noqa: BLE001
                errors.append(e)

        others = [Chats(Store(self.root / "handoff.sqlite3", lambda: {"elm", "lark"}), lambda who: self.now_as.get(who)) for _ in refs]
        threads = [threading.Thread(target=toggle, args=pair) for pair in zip(others, refs)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        read = self.c.journal.read()
        self.assertEqual(len({e["uid"] for e in read.events}), len(read.events))
        said = {}
        for e in read.events:
            said[e["stored"], e["who"]] = e["kind"] == "grant"
        kept = dict(((s, w), r is None) for s, w, r in self.rows("SELECT f.stored,g.who,g.revoked_at FROM file_grants g JOIN files f ON f.id=g.file"))
        self.assertEqual(said, kept)
        self.assertEqual(self.rows("SELECT * FROM file_events"), [])
        self.assertEqual(self.rows("SELECT n,mac FROM file_journal"), [read.head])

    def test_an_older_database_put_back_is_brought_up_to_the_journal_at_start(self):
        secret, other = self.sent("a.txt", b"secret"), self.sent("b.txt", b"other")
        self.c.share(other, "lark", True)
        with closing(sqlite3.connect(self.root / "handoff.sqlite3")) as db, closing(sqlite3.connect(self.root / "older")) as older:
            db.backup(older)
        self.c.delete(secret)
        self.c.share(other, "lark", False)
        self.c.s.close()  # the server is stopped while a copy is put back: a running one keeps a connection and its log beside the file
        for name in ("handoff.sqlite3-wal", "handoff.sqlite3-shm"):
            (self.root / name).unlink(missing_ok=True)
        shutil.copy(self.root / "older", self.root / "handoff.sqlite3")
        length = len(self.c.journal.read().events)
        again = self.opened()
        self.assertEqual(again.show(self.chat)["messages"][0]["files"][0].keys(), {"id", "deleted"})
        self.assertEqual(self.readers(again, 1), ["elm"])
        self.assertEqual(len(again.journal.read().events), length)  # playing it adds nothing
        for who in ("elm", "lark"):
            with self.assertRaises(Refused):
                again.attachment(who, secret, 0, self.now_as[who])

    def test_when_the_journal_cannot_be_trusted_nothing_is_read_or_given_and_taking_away_still_works(self):
        ref, other = self.sent(), self.sent("b.txt")
        events = self.c.journal.events_at
        good = events.read_bytes()
        for how, spoil in (("gone", events.unlink), ("older", lambda: events.write_bytes(good[:good.rindex(b"[")])),
                           ("changed", lambda: events.write_bytes(good.replace(b'"elm"', b'"dog"', 1))),
                           ("key gone", lambda: self.c.journal.key_at.rename(self.root / "aside"))):
            with self.subTest(how):
                spoil()
                c = self.opened()
                self.assertEqual([m["files"][0] for m in c.show(self.chat)["messages"]], [{"id": ref, "locked": True}, {"id": other, "locked": True}])
                for refused in (lambda: c.attachment("elm", ref, 0, self.now_as["elm"]), lambda: c.original(ref), lambda: c.share(ref, "lark", True),
                                lambda: c.reserve(self.chat, "c.txt", 1)):
                    with self.assertRaises(Refused):
                        refused()
                self.assertEqual(c.attachments("elm", "", self.now_as["elm"]), {"total": 0, "files": []})
                self.assertEqual(how == "gone", not events.exists())  # a missing one is not quietly begun again
                if how == "key gone":
                    (self.root / "aside").rename(self.c.journal.key_at)
                events.write_bytes(good)
                self.assertTrue(c._ready())  # put right, it is believed again without a restart
        events.unlink()
        c = self.opened()
        with self.assertRaisesRegex(Refused, "기록을 남기지 못했습니다"):
            c.share(ref, "elm", False)
        with self.assertRaisesRegex(Refused, "다 마치지 못했습니다"):
            c.delete(other)
        self.assertEqual(self.rows("SELECT kind FROM file_events ORDER BY id"), [("revoke",), ("delete",)])
        events.write_bytes(good)
        c.tidy()
        self.assertEqual([k for k, _ in self.kinds()], ["grant", "grant", "revoke", "delete"])

    def test_a_journal_that_is_another_history_is_refused(self):
        self.sent()
        other = Journal(self.root / "other", self.c.journal.key_at)
        other.create()
        shutil.copy(other.events_at, self.c.journal.events_at)
        self.assertFalse(self.opened().trusted)
        with self.assertRaises(Broken):
            Journal(self.root / "nowhere").read()

    def test_independent_signed_checkpoint_blocks_rollback_tamper_and_missing(self):
        data = self.root / "ext-data"
        data.mkdir()
        jdir = self.root / "ext-journal"
        cp = self.root / "ext-checkpoint"
        c = Chats(Store(data / "handoff.sqlite3", lambda: {"elm", "lark"}), lambda who: self.now_as.get(who), journal=jdir, checkpoint=cp)
        c.tidy()
        chat = {x["who"]: x["id"] for x in c.state()["chats"]}["elm"]
        held = c.reserve(chat, "a.txt", 5)
        c.part_path(held["stored"]).write_bytes(b"hello")
        ref = c.stage(held)["id"]
        c.say(chat, "hi", files=[ref])
        good_events = (jdir / "events").read_bytes()
        good_cp = cp.read_bytes()
        c.share(ref, "lark", True)
        later_cp = cp.read_bytes()
        self.assertNotEqual(good_cp, later_cp)

        # Roll back BOTH DB (via snapshot before share) and journal events, while independent checkpoint stays at later head
        (jdir / "events").write_bytes(good_events)
        c2 = Chats(Store(data / "handoff.sqlite3", lambda: {"elm", "lark"}), lambda who: self.now_as.get(who), journal=jdir, checkpoint=cp)
        self.assertFalse(c2.sync())
        with self.assertRaises(Refused):
            c2.original(ref)

        # Restore events, tamper checkpoint
        (jdir / "events").write_bytes(good_events)
        cp.write_bytes(later_cp.replace(b'"v":1', b'"v":2'))
        self.assertFalse(c2.sync())

        # Remove checkpoint completely -> fail closed
        cp.unlink()
        self.assertFalse(c2.sync())

        # Put back matching latest events + checkpoint -> trusted again
        cp.write_bytes(good_cp)
        c3 = Chats(Store(data / "handoff.sqlite3", lambda: {"elm", "lark"}), lambda who: self.now_as.get(who), journal=jdir, checkpoint=cp)
        self.assertFalse(c3.sync())  # DB file_journal is still ahead of good_events


if __name__ == "__main__":
    unittest.main()
