"""What a restore exercise may touch, what has to vouch for a restore from outside the server, and what comes back with old records.
The records "in use" and those of the exercise are two folders with one origin. Keys made for the test and made-up data only."""

import base64
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import backup_files
from backup_files import Failed, backup, recover_checkpoint, restore, verify_journal
from chat import Chats
from hooks import EVENT, Hooks, RETRY
from journal import Broken, Journal
import pull_backups
from recovery_fixture import confirm, outside, recover, verify
from store import Refused, Store

HOUR = 3600


def secret(n):
    return "whsec_" + base64.b64encode(bytes([n]) * 32).decode()


def tree(*roots):
    """Every file with its bytes, times and place on disk: equal only if nothing was written at all."""
    return {str(p): (p.read_bytes(), p.stat().st_mtime_ns, p.stat().st_ino) for root in roots for p in [root, *root.rglob("*")] if p.is_file()}


class Base(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.data, self.repo, self.back = self.root / "data", self.root / "repo", self.root / "restored"
        self.data.mkdir(mode=0o700)
        self.journal, self.checkpoint = self.root / "file-journal", self.root / "checkpoint" / "file-checkpoint"
        self.now = [1_900_000_000]
        self.registered = {"elm": "elm 1", "lark": "lark 1"}
        self.sent, self.answers = [], []

    def opened(self, data=None, journal=None, checkpoint=None, key=None):
        c = Chats(Store((data or self.data) / "handoff.sqlite3", lambda: {"elm", "lark"}, lambda: self.now[0]), self.registered.get,
                  journal=journal or self.journal, checkpoint=checkpoint or self.checkpoint, journal_key=key)
        c.tidy()
        return c

    def put(self, c, name, data=b"words"):
        chat = {x["who"]: x["id"] for x in c.state()["chats"]}["elm"]
        held = c.reserve(chat, name, len(data))
        c.part_path(held["stored"]).write_bytes(data)
        ref = c.stage(held)["id"]
        c.say(chat, name, files=[ref])
        return ref

    def reads(self, c, who, ref):
        try:
            return c.attachment(who, ref, 0, self.registered[who])[1]
        except Refused:
            return None


@unittest.skipUnless(shutil.which("age") and shutil.which("age-keygen"), "age is not installed")
class Sealed(Base):
    def setUp(self):
        super().setUp()
        self.key, self.recipient = self.make_key("key")

    def make_key(self, name):
        path = self.root / name
        subprocess.run(["age-keygen", "-o", str(path)], check=True, capture_output=True)
        return path, subprocess.run(["age-keygen", "-y", str(path)], check=True, capture_output=True, text=True).stdout.strip()

    def copy(self, recipient=None):
        return backup(self.data, self.repo, recipient or self.recipient, journal=self.journal, checkpoint=self.checkpoint)

    def quarantined(self, into=None, **said):
        return restore(self.repo, into or self.back, self.key, journal_copy=True, quarantine_files=True, journal_key=self.journal / "key",
                       expect_head=outside(self.repo), now=self.now[0], **said)

    def live(self):
        return {"journal": self.journal, "checkpoint": self.checkpoint}


class Exercise(Sealed):
    def setUp(self):
        super().setUp()
        self.c = self.opened()
        self.kept, self.other = self.put(self.c, "kept.txt", b"kept words"), self.put(self.c, "other.txt", b"other words")
        self.c.share(self.kept, "lark", True)
        self.copy()
        self.now[0] += 60

    def deleted_in_the_exercise(self, ref):
        with self.assertRaises(Refused):  # only noted: the exercise has no journal yet
            self.opened(self.back).delete(ref)

    def still_in_use(self):
        """The records in use after their own next look at their journal."""
        c = self.opened()
        self.assertTrue(c.trusted)
        self.assertEqual([self.reads(c, *x) for x in (("elm", self.kept), ("lark", self.kept), ("elm", self.other))], [b"kept words".decode()] * 2 + ["other words"])

    def test_the_whole_exercise_ends_no_share_and_deletes_no_file_in_use(self):
        in_use = tree(self.journal, self.checkpoint.parent)
        self.quarantined()
        self.deleted_in_the_exercise(self.other)
        self.assertEqual(tree(self.journal, self.checkpoint.parent), in_use)

        said = verify_journal(self.back, **self.live(), expect_head=outside(self.repo))  # only looked
        self.assertEqual({k: said[k] for k in ("applied", "purpose", "journal_shares_to_end", "journal_files_to_delete", "events_to_write_to_journal", "files_left",
                                               "files_to_unpack", "files_quarantined")},
                         {"applied": False, "purpose": "exercise", "journal_shares_to_end": 3, "journal_files_to_delete": 1, "events_to_write_to_journal": 4,
                          "files_left": 1, "files_to_unpack": 1, "files_quarantined": True})
        self.assertEqual(tree(self.journal, self.checkpoint.parent), in_use)

        own = self.root / "exercise-journal"
        done = verify_journal(self.back, **self.live(), expect_head=outside(self.repo), repo=self.repo, identity=self.key, exercise_journal=own)
        self.assertEqual((done["applied"], done["purpose"], done["files"], done["events_persisted"], done["files_quarantined"]), (True, "exercise", 1, 4, False))
        self.assertEqual(tree(self.journal, self.checkpoint.parent), in_use)
        self.assertEqual(sorted(p.name for p in (own / "file-journal").iterdir()), ["events", "exercise", "lock"])  # and not the key

        paths = done["exercise_journal"]
        e = self.opened(self.back, paths["file-journal"], paths["file-checkpoint"], self.journal / "key")
        self.assertTrue(e.trusted)
        self.assertEqual(e.original(self.kept)["name"], "kept.txt")
        e.share(self.kept, "lark", True)
        e.delete(self.kept)
        self.assertEqual(tree(self.journal, self.checkpoint.parent), in_use)
        self.still_in_use()

    def test_an_exercise_never_writes_to_the_journal_in_use_however_it_is_asked(self):
        in_use = tree(self.journal, self.checkpoint.parent)
        self.quarantined()
        self.deleted_in_the_exercise(self.other)
        said = verify_journal(self.back, **self.live(), expect_head=outside(self.repo))
        asked = dict(self.live(), expect_head=outside(self.repo), repo=self.repo, identity=self.key)
        with self.assertRaisesRegex(Failed, "restored as an exercise"):
            verify_journal(self.back, **asked, real_recovery=True, plan=said["plan"])
        with self.assertRaisesRegex(Failed, "give one"):
            verify_journal(self.back, **asked, real_recovery=True, plan=said["plan"], exercise_journal=self.root / "x")
        for inside in (self.journal / "x", self.back / "x", self.repo / "x", self.journal):
            with self.assertRaisesRegex(Failed, "must be outside|exists already"):
                verify_journal(self.back, **asked, exercise_journal=inside)
        # An ordinary restore that is an exercise, opened by a server that was given the journal in use
        plain = self.root / "plain"
        restore(self.repo, plain, self.key, **self.live(), expect_head=outside(self.repo))
        e = self.opened(plain)
        self.assertFalse(e.trusted)
        for refused in (lambda: e.delete(self.other), lambda: e.share(self.kept, "lark", False), lambda: e.original(self.kept)):
            with self.assertRaises(Refused):
                refused()
        with self.assertRaisesRegex(Failed, "exercise"):
            backup(plain, self.root / "repo-2", self.recipient, **self.live())
        with self.assertRaisesRegex(Failed, "exercise"):
            backup_files.confirm(plain)
        self.assertEqual(tree(self.journal, self.checkpoint.parent), in_use)
        self.still_in_use()

    def test_an_ordinary_restore_can_have_a_journal_of_its_own_and_records_in_use_refuse_it(self):
        in_use, own = tree(self.journal, self.checkpoint.parent), self.root / "own"
        out = restore(self.repo, self.back, self.key, **self.live(), expect_head=outside(self.repo), exercise_journal=own)
        paths = out["exercise_journal"]
        e = self.opened(self.back, paths["file-journal"], paths["file-checkpoint"], self.journal / "key")
        self.assertEqual(self.reads(e, "lark", self.kept), "kept words")
        e.delete(self.other)
        self.assertEqual(tree(self.journal, self.checkpoint.parent), in_use)
        self.assertFalse(self.opened(None, paths["file-journal"], paths["file-checkpoint"], self.journal / "key").trusted)
        with self.assertRaisesRegex(Failed, "exercise"):
            backup(self.data, self.repo, self.recipient, journal=paths["file-journal"], checkpoint=paths["file-checkpoint"], journal_key=self.journal / "key")
        # nor may one exercise use another's
        again = restore(self.repo, self.root / "second", self.key, **self.live(), expect_head=outside(self.repo), exercise_journal=self.root / "own-2")
        self.assertFalse(self.opened(self.root / "second", paths["file-journal"], paths["file-checkpoint"], self.journal / "key").trusted)
        self.assertTrue(again["exercise_journal"])

    def test_a_failed_exercise_leaves_no_journal_and_no_change(self):
        self.quarantined()
        own, before = self.root / "own", tree(self.journal, self.checkpoint.parent)
        with mock.patch.object(backup_files.recovery, "clear_file_quarantine", side_effect=sqlite3.OperationalError("full")), self.assertRaises(Failed):
            verify_journal(self.back, **self.live(), expect_head=outside(self.repo), repo=self.repo, identity=self.key, exercise_journal=own)
        self.assertFalse(own.exists())
        self.assertTrue(backup_files.status(self.back)["files_quarantined"])
        self.assertEqual(tree(self.journal, self.checkpoint.parent), before)

    def test_a_real_recovery_does_what_the_plan_said_or_nothing(self):
        self.quarantined(real_recovery=True)
        self.deleted_in_the_exercise(self.other)
        asked = dict(self.live(), expect_head=outside(self.repo), repo=self.repo, identity=self.key)
        before = tree(self.journal, self.checkpoint.parent)
        said = verify_journal(self.back, **asked)
        with self.assertRaisesRegex(Failed, "--plan"):
            verify_journal(self.back, **asked, real_recovery=True)
        with self.assertRaisesRegex(Failed, "real recovery; make an exercise"):
            verify_journal(self.back, **asked, exercise_journal=self.root / "own")
        self.assertEqual(tree(self.journal, self.checkpoint.parent), before)
        self.c.share(self.other, "lark", True)  # the journal went on after the plan
        moved = tree(self.journal, self.checkpoint.parent)
        with self.assertRaisesRegex(Failed, "changed since that plan"):
            verify_journal(self.back, **asked, real_recovery=True, plan=said["plan"])
        self.assertEqual(tree(self.journal, self.checkpoint.parent), moved)
        said = verify_journal(self.back, **asked)
        real, moved_too = backup_files._open, []

        def meanwhile(*a, **k):
            if not moved_too:
                moved_too.append(self.c.share(self.other, "lark", False))
            return real(*a, **k)

        with mock.patch.object(backup_files, "_open", meanwhile), self.assertRaisesRegex(Failed, "meanwhile"):
            verify_journal(self.back, **asked, real_recovery=True, plan=said["plan"])
        self.assertTrue(backup_files.status(self.back)["files_quarantined"])
        done = verify(self.back, **asked)
        self.assertEqual((done["purpose"], done["journal_shares_to_end"], done["journal_files_to_delete"]), ("recovery", 3, 1))

    def test_what_was_taken_back_here_outlasts_a_later_share_in_the_journal(self):
        self.c.share(self.kept, "lark", False)
        self.c.share(self.kept, "lark", True)  # after the copy: the quarantined records do not know
        self.c.share(self.other, "lark", True)
        self.quarantined(real_recovery=True)
        q = self.opened(self.back)
        with self.assertRaises(Refused):
            q.share(self.other, "lark", False)  # nothing to end as far as these records know; noted all the same
        verify(self.back, **self.live(), repo=self.repo, identity=self.key)
        r = self.opened(self.back)
        self.assertTrue(r.trusted)
        self.assertEqual([self.reads(r, "lark", f) for f in (self.kept, self.other)], [None, None])
        may, _ = backup_files._tally(r.journal.read().events)
        with closing(sqlite3.connect(self.back / "handoff.sqlite3")) as db:
            here = set(db.execute("SELECT f.stored,g.who,g.registration FROM file_grants g JOIN files f ON f.id=g.file WHERE g.revoked_at IS NULL"))
        self.assertEqual(here, may)  # the records and the journal say the same

    def test_a_note_the_copy_held_is_not_lost_by_restoring_it(self):
        old = self.repo.with_name("old-repo")
        shutil.copytree(self.repo, old)
        with mock.patch.object(Journal, "append", side_effect=OSError(28, "full")), self.assertRaises(Refused):
            self.c.delete(self.other)
        self.copy()  # the deletion is in the records only
        recover(self.repo, self.back, self.key, **self.live())
        self.assertTrue(self.opened(self.back).trusted)
        self.assertEqual(self.c.journal.read().events[-1]["kind"], "delete")
        recover(old, self.root / "older", self.key, **self.live())
        with self.assertRaises(Refused):
            self.opened(self.root / "older").original(self.other)

    def test_lifting_does_not_fail_over_what_came_after_and_reads_nothing_while_locked(self):
        verify_args = dict(self.live(), repo=self.repo, identity=self.key)
        self.quarantined(real_recovery=True)
        verify(self.back, **verify_args)
        c = self.opened(self.back)
        chat = {x["who"]: x["id"] for x in c.state()["chats"]}["elm"]
        held = c.reserve(chat, "waiting.txt", 5)
        c.part_path(held["stored"]).write_bytes(b"later")
        c.stage(held)  # on disk, not attached
        locked, hashed = [], []
        real_lock, real_hash = Journal.locked, backup_files._sha256_file

        def lock(journal):
            held = real_lock(journal)
            locked.append(1)
            return held

        with mock.patch.object(Journal, "locked", lock), mock.patch.object(backup_files, "_sha256_file", lambda p: hashed.append(bool(locked)) or real_hash(p)):
            self.assertEqual(verify(self.back, **verify_args)["files"], 2)
        self.assertIn(False, hashed)
        self.assertNotIn(True, hashed)
        # one changed between the reading and the locking is read again, and seen
        said = verify_journal(self.back, **verify_args, expect_head=outside(self.repo))
        real_locked = Journal.locked

        def spoiled(journal):
            for p in (self.back / "files" / "objects").glob("*/*"):
                p.write_bytes(p.read_bytes()[::-1])
            return real_locked(journal)

        with mock.patch.object(Journal, "locked", spoiled), self.assertRaisesRegex(Failed, "does not match"):
            verify_journal(self.back, **verify_args, expect_head=outside(self.repo), real_recovery=True, plan=said["plan"])


class Trust(Sealed):
    def setUp(self):
        super().setUp()
        self.c = self.opened()
        self.ref = self.put(self.c, "a.txt")
        self.first = self.copy()

    def whole_disk(self, name):
        """The repository, journal and checkpoint as they are now: what a disk image put back would hold."""
        into = self.root / name
        for part in (self.repo, self.journal, self.checkpoint.parent):
            shutil.copytree(part, into / part.name)
        return into / self.repo.name, {"journal": into / self.journal.name, "checkpoint": into / self.checkpoint.parent.name / self.checkpoint.name}

    def refused(self, pattern, repo, **said):
        with self.assertRaisesRegex(Failed, pattern):
            restore(repo, self.back, self.key, **said)
        self.assertFalse(self.back.exists())

    def test_only_the_outside_head_shows_a_whole_old_disk(self):
        repo, live = self.whole_disk("old-disk")
        old_head = outside(repo)
        self.c.delete(self.ref)
        self.copy()
        pin = self.root / "pin.json"
        shutil.copy(self.repo / "head.json", pin)
        restore(repo, self.root / "fooled", self.key, **live, expect_head=old_head)  # nothing inside is wrong with it
        for given in ({"head_pin": pin}, {"expect_head": outside(self.repo)}):
            with self.subTest(given=[*given]):
                self.refused("independent head", repo, **live, **given)
                with self.assertRaisesRegex(Failed, "independent head"):
                    verify_journal(self.root / "fooled", **live, **given)
        with self.assertRaisesRegex(Failed, "--head-pin"):
            verify_journal(self.root / "fooled", **live)
        self.refused("--head-pin", repo, **live)
        self.refused("SNAPSHOT:INDEX", repo, **live, expect_head="latest")
        self.refused("was changed", repo, **live, head_pin=self.tampered(pin))
        self.refused("only for", repo, **live, without_head_pin=True)

    def tampered(self, pin):
        bad = self.root / "bad-pin.json"
        bad.write_bytes(pin.read_bytes().replace(b'\\"n\\":2', b'\\"n\\":1'))
        self.assertNotEqual(bad.read_bytes(), pin.read_bytes())
        return bad

    def test_only_the_repository_head_shows_a_newest_snapshot_lost_since_the_outside_head(self):
        self.c.share(self.ref, "lark", True)
        second = self.copy()
        shutil.rmtree(self.repo / "snapshots" / second["snapshot"])
        # The outside head is older than the lost one, and in order by itself.
        self.refused("head.json names is missing", self.repo, **self.live(), expect_head=self.first["expect_head"])
        (self.repo / "head.json").unlink()
        self.refused("no head.json", self.repo, **self.live(), expect_head=self.first["expect_head"])
        self.refused("independent head names is missing|no head.json", self.repo, **self.live(), expect_head=second["expect_head"])

    def test_an_older_snapshot_is_restored_only_by_name_and_says_so(self):
        self.c.share(self.ref, "lark", True)
        second = self.copy()
        out = restore(self.repo, self.back, self.key, **self.live(), expect_head=second["expect_head"], snapshot=self.first["snapshot"])
        self.assertTrue(out["explicit_old_snapshot"])
        self.assertIn(f"OLDER than the newest known snapshot {second['snapshot']}", out["snapshot_note"])
        shutil.rmtree(self.repo / "snapshots" / second["snapshot"])  # the newest is damaged: head.json stays as it is
        out = restore(self.repo, self.root / "lost", self.key, **self.live(), expect_head=second["expect_head"], snapshot=self.first["snapshot"])
        self.assertIn(second["snapshot"], out["snapshot_note"])
        with self.assertRaisesRegex(Failed, "no such snapshot"):
            restore(self.repo, self.root / "none", self.key, **self.live(), expect_head=second["expect_head"], snapshot=second["snapshot"])

    def test_a_backup_newer_than_the_outside_head_is_restored(self):
        self.copy()
        out = restore(self.repo, self.back, self.key, **self.live(), expect_head=self.first["expect_head"])
        self.assertEqual((out["snapshot_note"], out["explicit_old_snapshot"]), ("the newest known", False))
        self.assertIn(self.first["snapshot"], out["known_until"])

    def test_a_backup_stopped_before_its_head_says_what_to_do_and_the_next_one_mends_it(self):
        with mock.patch.object(backup_files, "_replace_private", side_effect=OSError(28, "full")), self.assertRaises(Failed):
            self.copy()
        newest = sorted(p.name for p in (self.repo / "snapshots").iterdir())[-1]
        self.assertGreater(newest, self.first["snapshot"])
        self.refused("interrupted.*Run the backup again.*--snapshot", self.repo, **self.live(), expect_head=self.first["expect_head"])
        out = restore(self.repo, self.back, self.key, **self.live(), expect_head=self.first["expect_head"], snapshot=newest)
        self.assertEqual((out["explicit_old_snapshot"], "interrupted" in out["snapshot_note"]), (False, True))
        third = self.copy()
        self.assertEqual(restore(self.repo, self.root / "after", self.key, **self.live(), expect_head=self.first["expect_head"])["snapshot"], third["snapshot"])

    def test_with_nothing_kept_outside_only_quarantined_records_come_back(self):
        out = restore(self.repo, self.back, self.key, journal_copy=True, quarantine_files=True, journal_key=self.journal / "key", without_head_pin=True)
        self.assertEqual((out["known_until"], backup_files.status(self.back)["quarantine_reason"]),
                         ("not checked against anything outside", "unverified_journal_copy, unverified_head"))
        shutil.rmtree(self.journal)
        with self.assertRaisesRegex(Failed, "there is no journal; keep files quarantined"):
            verify_journal(self.back, **self.live(), expect_head=self.first["expect_head"])
        self.assertFalse(self.journal.exists())
        self.assertEqual(backup_files.status(self.back)["quarantine_reason"], "unverified_journal_copy, unverified_head")

    def test_a_lost_checkpoint_is_signed_again_only_on_outside_evidence(self):
        self.c.share(self.ref, "lark", True)
        second = self.copy()
        held = self.checkpoint.read_bytes()
        with self.assertRaisesRegex(Failed, "there is a checkpoint"):
            recover_checkpoint(self.data, **self.live(), expect_head=second["expect_head"], apply=True)
        self.checkpoint.unlink()
        self.assertFalse(self.opened().trusted)
        with self.assertRaisesRegex(Failed, "refusing to re-sign"):
            self.copy()
        with self.assertRaisesRegex(Failed, "--head-pin"):
            recover_checkpoint(self.data, **self.live(), apply=True)
        self.assertEqual(recover_checkpoint(self.data, **self.live(), expect_head=second["expect_head"])["applied"], False)
        self.assertFalse(self.checkpoint.exists())
        whole = (self.journal / "events").read_bytes()
        (self.journal / "events").write_bytes(b"\n".join(whole.split(b"\n")[:-2]) + b"\n")  # the records know better
        with self.assertRaisesRegex(Failed, "older than the independent head"):
            recover_checkpoint(self.data, **self.live(), expect_head=second["expect_head"], apply=True)
        with self.assertRaisesRegex(Failed, "older than this database"):
            recover_checkpoint(self.data, **self.live(), expect_head=self.first["expect_head"], apply=True)
        self.assertFalse(self.checkpoint.exists())
        (self.journal / "events").write_bytes(whole)
        done = recover_checkpoint(self.data, **self.live(), expect_head=second["expect_head"], apply=True)
        self.assertEqual((done["applied"], done["journal_events"], self.checkpoint.read_bytes()), (True, 2, held))
        self.assertTrue(self.opened().trusted)

    def test_an_original_sealed_for_a_replaced_key_is_sealed_anew(self):
        self.assertEqual(self.copy()["new_files"], 0)
        new_key, new_recipient = self.make_key("new-key")
        changed = self.copy(new_recipient)
        self.assertEqual((changed["new_files"], self.copy(new_recipient)["new_files"]), (1, 0))
        self.assertEqual(restore(self.repo, self.back, new_key, **self.live(), expect_head=outside(self.repo))["files"], 1)
        self.assertEqual(restore(self.repo, self.root / "by-old", self.key, **self.live(), expect_head=outside(self.repo), snapshot=self.first["snapshot"])["files"], 1)


class FirstStart(Base):
    def test_a_first_start_that_stopped_halfway_goes_on(self):
        with mock.patch.object(Journal, "write_checkpoint", side_effect=OSError(28, "full")):
            self.assertFalse(self.opened().trusted)
        self.assertEqual((self.journal.exists(), self.checkpoint.exists()), (True, False))
        c = self.opened()
        self.assertEqual((c.trusted, self.checkpoint.exists()), (True, True))
        self.put(c, "a.txt")

    def test_anything_ever_written_on_either_side_is_not_a_first_start(self):
        c = self.opened()
        empty = (self.journal / "events").read_bytes()
        self.put(c, "a.txt")
        self.checkpoint.unlink()
        full = (self.journal / "events").read_bytes()
        fresh = self.root / "fresh"
        fresh.mkdir()
        for data, events in ((self.data, full), (self.data, empty), (fresh, full)):  # both, the records only, the journal only
            (self.journal / "events").write_bytes(events)
            self.assertFalse(self.opened(data).trusted)
            self.assertFalse(self.checkpoint.exists())
        with self.assertRaises(Broken):
            Journal(self.journal, checkpoint=self.checkpoint).begin_checkpoint(Journal(self.journal).read(full))

    def test_a_file_the_journal_never_heard_of_is_not_a_first_start_either(self):
        c = self.opened()
        with mock.patch.object(Journal, "append", side_effect=OSError(28, "full")):
            self.put(c, "a.txt")
        self.assertEqual(Journal(self.journal).read().events, [])
        held = self.checkpoint.read_bytes()
        self.checkpoint.unlink()
        self.assertFalse(self.opened().trusted)
        self.assertFalse(self.checkpoint.exists())
        self.checkpoint.write_bytes(held)
        self.assertTrue(self.opened().trusted)

    @unittest.skipUnless(shutil.which("age"), "age is not installed")
    def test_a_backup_treats_a_first_start_the_same(self):
        self.opened()
        self.checkpoint.unlink()
        key = self.root / "key"
        subprocess.run(["age-keygen", "-o", str(key)], check=True, capture_output=True)
        to = subprocess.run(["age-keygen", "-y", str(key)], check=True, capture_output=True, text=True).stdout.strip()
        backup(self.data, self.repo, to, journal=self.journal, checkpoint=self.checkpoint)
        self.assertTrue(self.checkpoint.exists())
        self.checkpoint.unlink()  # with a snapshot there it is no first start
        with self.assertRaisesRegex(Failed, "re-sign"):
            backup(self.data, self.repo, to, journal=self.journal, checkpoint=self.checkpoint)


class Woken(Sealed):
    def post(self, url, body, headers):
        message = json.loads(body)
        if message.get("type") == "verification":
            self.sent.append((url, "verification"))
            return 200, json.dumps({"challenge": message["challenge"]}).encode()
        self.sent.append((url, message["eventId"], message["data"]["ref"]))
        answer = self.answers.pop(0) if self.answers else 200
        if isinstance(answer, Exception):
            raise answer
        return answer, b""

    def hooks(self, data=None):
        store = Store((data or self.data) / "handoff.sqlite3", lambda: {"elm", "lark"}, lambda: self.now[0])
        return Hooks(store, "https://galpi.example", self.post)

    def subscribe(self, h, who="elm", url="https://elm.invalid/hook", n=1):
        self.assertIn("result", h.answer(who, {"id": 1, "method": "events/subscribe", "params": {
            "name": EVENT, "delivery": {"mode": "webhook", "url": url, "secret": secret(n)}}}))

    def restored(self, into=None, keep=True):
        self.opened()
        self.copy()
        recover(self.repo, into or self.back, self.key, **self.live(), now=self.now[0])
        (confirm if keep else backup_files.confirm)(into or self.back, now=self.now[0])
        self.sent.clear()
        return self.hooks(into or self.back)

    def notice(self):
        return {n["who"]: n for n in backup_files.status(self.back)["notices"]}["elm"]

    def test_a_refused_notice_is_asked_again_as_the_same_event_until_taken(self):
        h = self.hooks()
        self.subscribe(h)
        h.store.create_task("lark", "일", "g", "d", "elm")
        r = self.restored()
        self.answers = [503, ConnectionRefusedError(), socket.gaierror(), 200]
        for i in range(4):
            r.deliver()
            r.deliver()  # not before its time
            self.assertEqual(len(self.sent), i + 1)
            r = self.hooks(self.back)  # and through a restart
            self.now[0] += RETRY[i]
        self.assertEqual((self.notice()["status"], self.notice()["tries"], len({s[1] for s in self.sent})), ("sent", 4, 1))
        r.deliver()
        self.assertEqual(len(self.sent), 4)

    def test_it_ends_after_the_last_try_or_when_there_is_nothing_left_to_tell(self):
        h = self.hooks()
        self.subscribe(h)
        ref = h.store.create_task("lark", "일", "g", "d", "elm")["task"]["id"]
        r = self.restored()
        self.answers = [503] * 50
        for _ in range(12):
            r.deliver()
            self.now[0] += max(RETRY)
        self.assertEqual((len(self.sent), self.notice()["status"]), (len(RETRY) + 1, "failed"))
        for end in (lambda x: x.store.done("elm", ref, 1, "completed", "끝"), lambda x: x.read_inbox("elm")):
            shutil.rmtree(self.back)
            r = self.restored()
            self.answers = [503]
            r.deliver()
            self.assertEqual(self.notice()["status"], "retry")
            end(r)
            self.now[0] += max(RETRY)
            r.deliver()
            self.assertEqual((len(self.sent), self.notice()["status"]), (1, "skipped"))

    def test_one_that_may_have_arrived_is_not_sent_again_and_a_gone_receiver_passes_it_on(self):
        h = self.hooks()
        self.subscribe(h)
        h.store.create_task("lark", "일", "g", "d", "elm")
        r = self.restored()
        self.answers = [TimeoutError()]
        r.deliver()
        self.now[0] += max(RETRY)
        r.deliver()
        self.assertEqual((len(self.sent), self.notice()["status"]), (1, "unknown"))
        shutil.rmtree(self.back)
        self.subscribe(h, url="https://elm.invalid/second")
        r = self.restored()
        self.answers = [410]
        r.deliver()
        r.deliver()
        self.assertEqual((len({s[0] for s in self.sent}), self.notice()["status"]), (2, "sent"))

    def test_a_subscription_in_the_copy_waits_until_it_is_made_again(self):
        h = self.hooks()
        self.subscribe(h)
        old = h.store.create_task("lark", "일", "g", "d", "elm")["task"]["id"]
        r = self.restored(keep=False)
        self.assertEqual(backup_files.status(self.back)["held_webhooks"], 1)
        self.now[0] += 10
        new = r.store.create_task("lark", "새 일", "g", "d", "elm")["task"]["id"]
        r.deliver()
        self.assertEqual((self.sent, self.notice()["status"]), ([], "pending"))
        self.subscribe(r, n=2)
        self.assertEqual(self.sent, [("https://elm.invalid/hook", "verification")])  # whoever answers there now is asked first
        r.deliver()
        self.assertEqual({s[2] for s in self.sent[1:]}, {old, new})
        self.assertEqual(backup_files.status(self.back)["held_webhooks"], 0)

    def test_the_number_after_a_restore_is_none_that_was_seen_before(self):
        h = self.hooks()
        key = h.link("lark").rsplit("/", 1)[-1]
        self.opened()
        self.copy()
        for i in range(3):  # after the copy
            h.store.create_task("elm", f"{i}", "g", "d", "lark")
        seen = {h.number(key)}
        for name in ("one", "two"):  # the same copy put back twice
            self.now[0] += HOUR
            into = self.root / name
            recover(self.repo, into, self.key, **self.live(), now=self.now[0])
            r = self.hooks(into)
            self.assertEqual(r.number(key), 0)  # still, until it is confirmed
            confirm(into, now=self.now[0])
            self.assertEqual(r.number(key), 0)  # and until there is something
            for i in range(3):
                r.store.create_task("elm", f"{i}", "g", "d", "lark")
                n = r.number(key)
                self.assertNotIn(n, seen)
                self.assertEqual(n, r.number(key))
                seen.add(n)
        backup(into, self.root / "repo-2", self.recipient, **self.live())  # a copy of what was restored
        self.now[0] += HOUR
        recover(self.root / "repo-2", self.root / "three", self.key, **self.live(), now=self.now[0])
        r = self.hooks(self.root / "three")
        self.assertEqual(r.number(key), n)
        confirm(self.root / "three", now=self.now[0])
        r.store.create_task("elm", "넷", "g", "d", "lark")
        self.assertNotIn(r.number(key), seen)


class Quiet(Base):
    def test_a_backup_older_than_thirty_hours_is_said_without_the_server(self):
        made = 1_800_000_000
        body = {"v": 1, "snapshot": "00000001-20270115T080000Z", "made_at": made, "head": {"ident": "i", "n": 0, "mac": "0" * 64}, "index_sha256": "0" * 64,
                "journal_age_sha256": "0" * 64}
        pin = self.root / "pin.json"
        write = lambda b: pin.write_text(json.dumps({"body": json.dumps(b), "mac": "0" * 64}))
        write(body)
        for hours, stale in ((0, False), (30, False), (30.2, True), (-2, True)):
            with self.subTest(hours=hours):
                self.assertEqual(pull_backups.check(pin, now=made + hours * HOUR)["stale"], stale)
        run = lambda: subprocess.run([sys.executable, "-B", pull_backups.__file__, "--check-only", "--dest", str(self.root), "--head-pin", str(pin)],
                                     capture_output=True, text=True)
        write(body | {"made_at": int(datetime.now(timezone.utc).timestamp()) - 31 * HOUR})
        self.assertEqual((run().returncode, "STALE" in run().stderr), (pull_backups.EXIT_STALE, True))
        write(body | {"made_at": int(datetime.now(timezone.utc).timestamp()) - HOUR})
        self.assertEqual(run().returncode, 0)
        os.unlink(pin)
        self.assertEqual(run().returncode, 1)


if __name__ == "__main__":
    unittest.main()
