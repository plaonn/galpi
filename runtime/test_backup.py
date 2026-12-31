"""The encrypted incremental copy of records and attached files, its restore with the files' journal, and pruning.
Keys made for the test and made-up data only."""

from contextlib import closing
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

import backup_files
from backup_files import Failed, backup, head, prune
from chat import Chats
import files
from recovery_fixture import recover as restore, verify
from store import Refused, Store

SECRET_NAME, SECRET_TEXT = "비밀-계획.txt", "아무에게도 보이면 안 되는 본문 " * 200


@unittest.skipUnless(shutil.which("age") and shutil.which("age-keygen"), "age is not installed")
class Copy(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.data, self.repo, self.back = self.root / "data", self.root / "repo", self.root / "restored"
        self.data.mkdir()
        self.journal = self.root / "file-journal"
        self.checkpoint = self.root / "file-checkpoint"
        self.key, self.recipient = self.make_key("key")
        self.now_as = {"elm": "elm, first", "lark": "lark, first"}
        self.c = self.opened(self.data)
        self.c.state()  # makes the base conversations
        self.chat = "H-%d" % self.c.s._look(lambda db, now: db.execute("SELECT id FROM chats WHERE who='elm' AND base").fetchone())[0]
        self.sent = [self.put(SECRET_NAME, SECRET_TEXT.encode()), self.put("b.bin", bytes(range(256)) * 1000)]
        self.c.say(self.chat, "함께", files=[f["id"] for f in self.sent])
        self.waiting = self.put("보내기-전.txt", b"not yet sent")
        (self.data / "web-password").write_text("not part of a copy")

    def make_key(self, name, *more):
        path = self.root / name
        made = subprocess.run(["age-keygen", *more, "-o", str(path)], capture_output=True, text=True)
        if made.returncode:
            return None, None
        return path, subprocess.run(["age-keygen", "-y", str(path)], capture_output=True, text=True, check=True).stdout.strip()

    def opened(self, data, **more):
        more.setdefault("journal", self.journal)
        more.setdefault("checkpoint", self.checkpoint)
        c = Chats(Store(data / "handoff.sqlite3", lambda: {"elm", "lark"}), lambda who: self.now_as.get(who), **more)
        c.tidy()
        return c

    def put(self, name, data):
        held = self.c.reserve(self.chat, name, len(data))
        self.c.part_path(held["stored"]).write_bytes(data)
        return self.c.stage(held)

    def tree(self, root):
        return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file() and not p.name.endswith(("-wal", "-shm"))}

    def copy(self):
        return backup(self.data, self.repo, self.recipient, journal=self.journal, checkpoint=self.checkpoint)

    def back_up(self, into=None, **said):
        """Restore, by default with the live external journal and independent signed checkpoint."""
        if not said:
            said = {"journal": self.journal, "checkpoint": self.checkpoint}
        elif "journal" in said and "checkpoint" not in said and "expect" not in said:
            said["checkpoint"] = self.checkpoint
        return restore(self.repo, into or self.back, said.pop("identity", self.key), **said)

    def nothing_restored(self):
        self.assertEqual(sorted(p.name for p in self.root.iterdir() if "restored" in p.name), [])

    def refused(self, pattern="", **said):
        with self.assertRaisesRegex(Failed, pattern) as e:
            self.back_up(**said)
        self.nothing_restored()
        for secret in (SECRET_NAME, SECRET_TEXT[:10]):
            self.assertNotIn(secret, str(e.exception))

    def reads(self, c, who="elm", ident=None):
        """What that assistant gets of a file: its text, True where it may read but no text is given, None where it may not."""
        try:
            body = c.attachment(who, ident or self.sent[0]["id"], 0, self.now_as[who])[1]
        except Refused:
            return None
        return True if body is None else body

    def plain(self, path):
        return subprocess.run(["age", "-d", "-i", str(self.key), str(path)], capture_output=True, check=True).stdout

    def sealed(self, data, path):
        path.unlink(missing_ok=True)
        subprocess.run(["age", "-r", self.recipient, "-o", str(path)], input=data, check=True)

    def snapshot(self):
        return sorted((self.repo / "snapshots").iterdir())[-1]

    def test_there_and_back(self):
        before = self.tree(self.data)
        made = self.copy()
        self.assertEqual(self.tree(self.data), before)  # the source is only read, and no work directory stays
        self.assertEqual((made["files"], made["new_files"]), (2, 2))
        self.assertEqual({p.stat().st_mode & 0o777 for p in self.repo.rglob("*") if p.is_file()}, {0o600})
        sealed = b"".join(self.tree(self.repo).values())
        key = (self.journal / "key").read_text().strip()
        for plain in (SECRET_NAME.encode(), SECRET_TEXT[:20].encode(), b"SQLite format", hashlib.sha256(SECRET_TEXT.encode()).hexdigest().encode(), key.encode()):
            self.assertNotIn(plain, sealed)
        out = self.back_up()
        self.assertEqual((out["files"], out["bytes"], out["shares_taken_back"]), (2, len(SECRET_TEXT.encode()) + 256000, 0))
        self.assertEqual(self.back.stat().st_mode & 0o777, 0o700)
        self.assertEqual({p.stat().st_mode & 0o777 for p in self.back.rglob("*") if p.is_file()}, {0o600})
        self.assertTrue((self.back / "restored").exists())
        self.assertFalse((self.back / "file-journal").exists())
        self.assertFalse((self.back / "web-password").exists())
        again = self.opened(self.back)
        shown, was = again.show(self.chat), self.c.show(self.chat)
        self.assertEqual(shown["messages"], was["messages"])
        self.assertNotIn("staged", shown)  # what was not sent is not in a copy
        self.assertIn("staged", was)  # and is still where it was
        self.assertEqual(self.reads(again), SECRET_TEXT)
        again.share(self.sent[0]["id"], "lark", True)  # and it goes on writing the restored journal
        self.assertTrue(again.trusted)

    def test_what_one_sending_saved_is_still_known_after_a_restore(self):
        once, words = "0f" * 16, "복원 뒤에도 한 번"
        said = self.c.say(self.chat, words, files=[self.waiting["id"]], once=once)
        rows = lambda c: c.s._look(lambda db, now: [tuple(r) for r in db.execute("SELECT once, message, ended FROM said ORDER BY once")])
        kept, told = rows(self.c), self.c.sent(once)
        self.assertEqual((len(kept), kept[0][0], said["message"]), (1, once, told["message"]))
        self.copy()
        self.back_up()
        again = self.opened(self.back)
        self.assertEqual(rows(again), kept)
        self.assertEqual(again.sent(once), told)
        before = again.show(self.chat)["messages"]
        self.assertEqual(again.say(self.chat, words, once=once), told)  # sent again to the restored records: nothing is added
        self.assertEqual((again.show(self.chat)["messages"], rows(again)), (before, kept))
        with self.assertRaisesRegex(Refused, "다른 말에 쓴"):
            again.say(self.chat, "다른 말", once=once)

    def test_outbound_restore_never_resurrects_a_grant_draft_or_deleted_file(self):
        from test_outbound import upload
        shown = self.now_as["elm"]
        keep, revoke, delete, draft = [upload(self.c, self.chat, shown) for _ in range(4)]
        args = dict(files=[keep, revoke, delete], request_key="one", presented=shown, chat=self.chat)
        sent = self.c.contact("elm", "notice", "photo", "ready", **args)
        self.copy()
        self.c.share(revoke, "elm", False)
        self.c.delete(delete)
        self.back_up()
        again = self.opened(self.back)
        receipt = again.contact("elm", "notice", "photo", "ready", **args)
        self.assertEqual((receipt["message"], receipt["replayed"]), (sent["message"], True))
        self.assertEqual(self.reads(again, ident=keep), "abc")
        self.assertIsNone(self.reads(again, ident=revoke))
        self.assertIsNone(self.reads(again, ident=delete))
        self.assertRaises(Refused, again.original, delete)
        self.assertRaises(Refused, again.finish_upload, "elm", shown, self.chat, draft)
        self.assertEqual(again.attachments("lark", presented=self.now_as["lark"])["total"], 0)

    def test_an_original_is_sent_once_and_a_later_run_adds_only_what_is_new(self):
        first = self.copy()
        objects = self.tree(self.repo / "objects")
        second = self.copy()
        self.assertEqual((second["new_files"], second["new_bytes"], self.tree(self.repo / "objects")), (0, 0, objects))
        self.assertLess(second["bytes_to_send"], 30_000)  # the compressed records, the list and the journal
        third_file = self.put("c.bin", bytes(range(256)) * 4000)
        self.c.say(self.chat, "하나 더", files=[third_file["id"]])
        third = self.copy()
        self.assertEqual(third["new_files"], 1)
        self.assertLess(abs(third["new_bytes"] - 1_024_000), 3000)
        self.assertLess(third["bytes_to_send"] - third["new_bytes"], 30_000)
        self.assertEqual(self.back_up()["files"], 3)
        spoiled = next((self.repo / "objects").iterdir())  # one that went bad where it is kept is made again
        spoiled.write_bytes(spoiled.read_bytes()[:-1])
        self.assertEqual(self.copy()["new_files"], 1)
        self.assertEqual(first["new_files"], 2)

    def test_deleted_and_taken_back_after_a_copy_stay_so_when_it_is_restored(self):
        secret, other = self.sent[0]["id"], self.sent[1]["id"]
        self.c.share(other, "lark", True)
        self.copy()
        self.c.delete(secret)
        self.c.share(other, "elm", False)
        out = self.back_up()
        self.assertEqual((out["files"], out["events_played"]), (1, 2))
        again = self.opened(self.back)
        shown = again.show(self.chat)["messages"][0]["files"]
        self.assertEqual((sorted(shown[0]), shown[1]["readers"]), (["deleted", "id"], ["lark"]))
        self.assertEqual((self.reads(again), self.reads(again, "elm", other), self.reads(again, "lark", other)), (None, None, True))
        self.assertEqual([f["id"] for f in again.attachments("lark", "", "lark, first")["files"]], [other])
        self.assertEqual(again.attachments("elm", "", "elm, first")["total"], 0)
        everything = b"".join(self.tree(self.back).values())
        for trace in (SECRET_NAME.encode(), SECRET_TEXT[:20].encode(), hashlib.sha256(SECRET_TEXT.encode()).hexdigest().encode()):
            self.assertNotIn(trace, everything)

    def test_a_later_share_is_that_one_registration_of_that_one_file(self):
        secret, other = self.sent[0]["id"], self.sent[1]["id"]
        self.copy()
        self.c.share(secret, "elm", False)
        self.c.share(other, "elm", False)
        self.now_as["elm"] = "elm, second"
        self.c.share(secret, "elm", True)  # this file, this registration, after the taking back
        self.back_up()
        again = self.opened(self.back)
        self.assertEqual((self.reads(again), self.reads(again, "elm", other)), (SECRET_TEXT, None))
        self.now_as["elm"] = "elm, first"  # the one before does not come back with it
        self.assertIsNone(self.reads(again))

    def test_no_journal_or_an_older_a_changed_or_another_one_restores_nothing(self):
        self.copy()
        early = (self.journal / "events").read_bytes()
        self.c.share(self.sent[0]["id"], "elm", False)
        now = (self.journal / "events").read_bytes()
        self.copy()  # this snapshot saw the taking back
        self.c.share(self.sent[0]["id"], "lark", True)
        latest = (self.journal / "events").read_bytes()
        expect = head(self.journal)["expect"]

        aside = self.root / "kept"
        aside.mkdir()
        shutil.copy(self.journal / "key", aside / "key")
        holding = lambda data: (aside / "events").write_bytes(data)
        with self.assertRaisesRegex(Failed, "--journal DIR"):
            restore(self.repo, self.back, self.key)
        with self.assertRaisesRegex(Failed, "--journal DIR"):
            restore(self.repo, self.back, self.key, journal=self.journal, journal_copy=True)
        with self.assertRaisesRegex(Failed, "checkpoint|expect"):
            restore(self.repo, self.back, self.key, journal=self.journal)
        self.refused("cannot be read|no journal", journal=self.root / "nowhere")
        lines = latest.split(b"\n")
        for why, data in (("older than a snapshot|older than its independent checkpoint", early), ("changed", latest.replace(b'"lark"', b'"mine"', 1)),
                          ("changed, dropped or moved", b"\n".join(lines[:1] + lines[2:])),
                          ("changed, dropped or moved", b"\n".join(lines[:1] + [lines[2], lines[1]] + lines[3:])),
                          ("cannot be read|another|not this key", b"")):
            holding(data)
            self.refused(why, journal=aside)
        holding(latest)
        (aside / "key").write_text("0" * 64)
        self.refused("not this key|was changed", journal=aside)
        other = self.root / "other"
        other.mkdir()
        shutil.copy(self.journal / "key", other / "key")
        from journal import Journal
        Journal(other).create()
        self.refused("another", journal=other)
        shutil.copy(self.journal / "key", aside / "key")
        holding(now)  # cut after the last copy: seen by checkpoint and by expect
        self.refused("expected point|older than its independent checkpoint", journal=aside, expect=expect)
        holding(latest)
        first = sorted((self.repo / "snapshots").iterdir())[0].name
        self.assertEqual(self.back_up(journal=aside, expect=expect)["events_played"], 1)  # the newest saw the taking back
        self.assertEqual(self.back_up(self.root / "from-first", journal=aside, snapshot=first)["events_played"], 2)

    def test_snapshots_keep_the_order_they_were_made_in_and_their_names(self):
        with mock.patch.object(backup_files.time, "time", lambda: 1_800_000_000):
            made = [self.copy()["snapshot"] for _ in range(5)]
        with mock.patch.object(backup_files.time, "time", lambda: 1_700_000_000):  # the clock set back
            made.append(self.copy()["snapshot"])
        self.assertEqual((sorted(made), self.back_up()["snapshot"]), (made, made[-1]))
        shutil.rmtree(self.back)
        (self.repo / "snapshots" / made[0]).rename(self.repo / "snapshots" / ("00000099" + made[0][8:]))
        self.refused("under the name")
        with self.assertRaisesRegex(Failed, "under the name"):
            prune(self.repo, self.journal, apply=True)

    def test_with_only_the_copy_of_the_journal_restore_fails_closed_or_quarantines_files(self):
        self.copy()
        kept_key = self.root / "journal-key-kept-elsewhere"
        shutil.copy(self.journal / "key", kept_key)
        # Ordinary --journal-copy without --quarantine-files MUST fail closed.
        with self.assertRaisesRegex(Failed, "quarantine-files|fails closed"):
            restore(self.repo, self.back, self.key, journal_copy=True, journal_key=kept_key)
        self.nothing_restored()
        with self.assertRaisesRegex(Failed, "--journal-key"):
            restore(self.repo, self.back, self.key, journal_copy=True, quarantine_files=True)
        self.nothing_restored()
        shutil.rmtree(self.data)  # the server data dir is gone
        out = restore(self.repo, self.back, self.key, journal_copy=True, quarantine_files=True, journal_key=kept_key)
        self.assertEqual((out["files"], out["unpacked"], out["shares_taken_back"], out["files_quarantined"]), (2, 0, 2, True))
        self.assertFalse((self.back / "file-journal").exists())
        again = self.opened(self.back)
        self.assertFalse(again.trusted)
        self.assertEqual(again.show(self.chat)["messages"][0]["files"][0], {"id": self.sent[0]["id"], "locked": True, "quarantined": True})
        self.assertIsNone(self.reads(again))
        with self.assertRaises(Refused):
            again.original(self.sent[0]["id"])
        with self.assertRaises(Refused):
            again.share(self.sent[0]["id"], "elm", True)
        # Lifting quarantine requires verifying the trusted live journal + independent checkpoint.
        v_out = verify(self.back, self.journal, self.checkpoint, repo=self.repo, identity=self.key)
        self.assertEqual((v_out["files"], v_out["files_quarantined"]), (2, False))
        again2 = self.opened(self.back)
        self.assertTrue(again2.trusted)
        self.assertIsNone(self.reads(again2))  # shares revoked during quarantine stay revoked until explicitly re-shared
        again2.share(self.sent[0]["id"], "elm", True)
        self.assertEqual(self.reads(again2), SECRET_TEXT)

    def test_a_copy_taken_while_words_and_files_arrive_is_whole(self):
        stop, errors = threading.Event(), []

        def arrive():
            try:
                for i in range(200):
                    if stop.is_set():
                        break
                    self.c.say(self.chat, f"더 {i}", files=[self.put(f"{i}.txt", f"{i}".encode() * 100)["id"]]) if i < 2 else self.c.say(self.chat, f"더 {i}")
            except Exception as e:  # noqa: BLE001
                errors.append(e)

        self.c.unstage(self.waiting["id"])
        writer = threading.Thread(target=arrive)
        writer.start()
        try:
            self.copy()
        finally:
            stop.set()
            writer.join()
        self.assertEqual(errors, [])
        self.assertGreaterEqual(self.back_up()["files"], 2)
        again = self.opened(self.back)
        self.assertTrue(again.trusted)

    def test_deleted_while_the_copy_is_being_made_it_starts_over(self):
        real, ident = backup_files.open_file, self.sent[0]["id"]

        def deleted_first(files_at, stored):
            self.c.delete(ident)
            return real(files_at, stored)

        with mock.patch.object(backup_files, "open_file", deleted_first):
            made = self.copy()
        self.assertEqual((made["files"], len(list((self.repo / "snapshots").iterdir()))), (1, 1))

        def gone(files_at, stored):
            raise FileNotFoundError

        shutil.rmtree(self.repo)
        with mock.patch.object(backup_files, "open_file", gone), self.assertRaisesRegex(Failed, "missing"):
            self.copy()  # gone without the user's deleting it: still no copy
        self.assertEqual(list((self.repo / "snapshots").iterdir()), [])

    def test_a_copy_that_would_not_be_whole_is_not_made(self):
        path = Path(self.c.original(self.sent[1]["id"])["path"])
        good = path.read_bytes()
        for spoil in (lambda: path.unlink(), lambda: path.write_bytes(good[:-1]), lambda: path.write_bytes(b"x" + good[1:])):
            spoil()
            with self.assertRaises(Failed):
                self.copy()
            path.write_bytes(good)
            self.assertEqual(list((self.repo / "snapshots").iterdir()), [])
            self.assertEqual(list(self.data.glob(".backup-*")), [])
        with self.assertRaises(Failed):
            backup(self.data, self.repo, "age1nobody")
        with mock.patch.object(backup_files.os, "rename", side_effect=OSError(28, "full")), self.assertRaises(Failed):
            self.copy()
        self.assertEqual(list((self.repo / "snapshots").iterdir()), [])
        (self.journal / "events").rename(self.root / "events")
        with self.assertRaisesRegex(Failed, "journal"):
            self.copy()
        self.assertFalse((self.journal / "events").exists())  # a missing journal is not quietly begun again
        (self.root / "events").rename(self.journal / "events")
        self.assertEqual(self.copy()["files"], 2)

    def test_a_cut_changed_forged_or_foreign_copy_restores_nothing(self):
        self.copy()
        pristine = self.tree(self.repo)

        def whole():
            shutil.rmtree(self.repo)
            for name, data in pristine.items():
                (self.repo / name).parent.mkdir(parents=True, exist_ok=True)
                (self.repo / name).write_bytes(data)

        snap = self.snapshot().name
        one = next(n for n in pristine if n.startswith("objects/"))
        for name in (f"snapshots/{snap}/db.age", f"snapshots/{snap}/manifest.age", one):
            sealed = pristine[name]
            for how, data in (("empty", b""), ("half", sealed[:len(sealed) // 2]), ("flipped", sealed[:-20] + bytes([sealed[-20] ^ 1]) + sealed[-19:])):
                with self.subTest(name=name, how=how):
                    (self.repo / name).write_bytes(data)
                    self.refused()
                    whole()
        (self.repo / one).unlink()
        self.refused()
        whole()
        other, _ = self.make_key("other")
        self.refused("decrypted", journal=self.journal, identity=other)

        manifest = self.repo / "snapshots" / snap / "manifest.age"
        outer = json.loads(self.plain(manifest))
        body = json.loads(outer["body"])
        with self.subTest("anyone can encrypt to the public key, not sign"):
            body["files"].pop()
            self.sealed(json.dumps({"body": json.dumps(body), "mac": outer["mac"]}).encode(), manifest)
            self.refused("was changed")
            whole()
        key = backup_files.Journal(self.journal)
        cases = {"outside": lambda b: b["files"][0].update(stored="../../../escaped"), "object": lambda b: b["files"][0].update(object="../../escaped"),
                 "kind": lambda b: b.update(v=2), "huge": lambda b: b["db"].update(size=1 << 60), "fewer": lambda b: b["files"].pop(),
                 "other bytes": lambda b: b["files"][0].update(sha256="0" * 64), "too big": lambda b: b["files"][0].update(size=files.ONE + 1)}
        for how, change in cases.items():
            with self.subTest("signed but impossible", how=how):
                body = json.loads(outer["body"])
                change(body)
                self.sealed(backup_files._signed(key, "manifest", body), manifest)
                self.refused()
        whole()
        self.assertFalse((self.root / "escaped").exists())
        self.assertEqual(self.back_up()["files"], 2)

    def test_a_target_that_exists_is_left_alone_and_a_failure_halfway_leaves_nothing(self):
        self.copy()
        for make in (lambda: self.back.mkdir(), lambda: (self.back / "keep").write_text("mine")):
            make()
            with self.assertRaisesRegex(Failed, "exists"):
                self.back_up()
        self.assertEqual(self.tree(self.back), {"keep": b"mine"})
        shutil.rmtree(self.back)
        real, seen = backup_files._sync, []

        def full(path):
            seen.append(path)
            if len(seen) == 2:
                raise OSError(28, "no space")
            real(path)

        for patch in (mock.patch.object(backup_files, "_sync", full), mock.patch.object(backup_files.os, "rename", side_effect=OSError(28, "full")),
                      mock.patch.object(backup_files, "replay", side_effect=sqlite3.OperationalError("full"))):
            with patch, self.assertRaises(Failed):
                self.back_up()
            self.nothing_restored()

    def test_pruning_keeps_thirty_days_the_newest_and_what_they_name(self):
        day = 86400
        start = 1_800_000_000
        with mock.patch.object(backup_files.time, "time", lambda: start):
            self.copy()
        self.c.delete(self.sent[0]["id"])
        with mock.patch.object(backup_files.time, "time", lambda: start + 5 * day):
            self.copy()
        before = self.tree(self.repo)
        said = prune(self.repo, self.journal, now=start + 20 * day)
        self.assertEqual((said["snapshots_removed"], said["originals_removed"], said["applied"]), (0, 0, False))
        said = prune(self.repo, self.journal, now=start + 32 * day)
        self.assertEqual((said["snapshots_kept"], said["snapshots_removed"], said["originals_removed"]), (1, 1, 1))
        self.assertEqual(self.tree(self.repo), before)  # only said
        self.assertGreater(said["bytes"], len(SECRET_TEXT))
        self.assertEqual(prune(self.repo, self.journal, apply=True, now=start + 400 * day)["snapshots_removed"], 1)
        self.assertEqual((len(list((self.repo / "snapshots").iterdir())), len(list((self.repo / "objects").iterdir()))), (1, 1))
        self.assertEqual(self.back_up()["files"], 1)
        index = self.snapshot() / "index"
        index.write_bytes(index.read_bytes().replace(b"made_at", b"made_aT"))
        with self.assertRaisesRegex(Failed, "nothing is removed|changed"):
            prune(self.repo, self.journal, apply=True, now=start + 400 * day)
        with self.assertRaisesRegex(Failed, "at least a day"):
            prune(self.repo, self.journal, keep_days=0)

    def test_records_from_before_attachments_copy_too(self):
        old = self.root / "old"
        old.mkdir()
        with closing(sqlite3.connect(old / "handoff.sqlite3")) as db:
            db.executescript("CREATE TABLE things(x); INSERT INTO things VALUES(1);")
        backup(old, self.root / "old-repo", self.recipient)
        out = restore(self.root / "old-repo", self.back, self.key, journal=self.root / "old-file-journal", checkpoint=self.root / "old-file-checkpoint")
        self.assertEqual((out["files"], out["events_played"]), (0, 0))

    def test_a_post_quantum_key_works_where_age_has_it(self):
        key, recipient = self.make_key("pq")
        if not key:
            self.skipTest("this age has no post-quantum keys")
        self.assertTrue(recipient.startswith("age1pq1"))
        backup(self.data, self.repo, recipient, journal=self.journal, checkpoint=self.checkpoint)
        self.assertEqual(restore(self.repo, self.back, key, journal=self.journal, checkpoint=self.checkpoint)["files"], 2)

    def test_the_commands_say_why_and_return_failure(self):
        script = Path(backup_files.__file__)
        run = lambda *args: subprocess.run([sys.executable, str(script), *map(str, args)], capture_output=True, text=True, cwd=script.parent)
        made = run("backup", "--data", self.data, "--repo", self.repo, "--recipient", self.recipient, "--journal", self.journal, "--checkpoint", self.checkpoint)
        self.assertEqual((made.returncode, json.loads(made.stdout)["files"]), (0, 2), made.stderr)
        base = ("restore", "--repo", self.repo, "--identity", self.key, "--into", self.back)
        silent = run(*base)
        self.assertEqual((silent.returncode, "--journal" in silent.stderr, "Traceback" in silent.stderr), (1, True, False))
        where = json.loads(run("head", "--journal", self.journal, "--checkpoint", self.checkpoint).stdout)["expect"]
        untrusted = run(*base, "--journal", self.journal, "--checkpoint", self.checkpoint, "--expect", where)
        self.assertEqual((untrusted.returncode, "--head-pin" in untrusted.stderr), (1, True))
        pinned = ("--expect-head", json.loads(made.stdout)["expect_head"])
        back = run(*base, "--journal", self.journal, "--checkpoint", self.checkpoint, "--expect", where, *pinned)
        self.assertEqual((back.returncode, json.loads(back.stdout)["files"]), (0, 2), back.stderr)
        said = run("prune", "--repo", self.repo, "--journal", self.journal, "--checkpoint", self.checkpoint)
        self.assertEqual(json.loads(said.stdout)["applied"], False, said.stderr)
        again = run(*base, "--journal", self.journal, "--checkpoint", self.checkpoint)
        self.assertEqual((again.returncode, "exists" in again.stderr, "Traceback" in again.stderr), (1, True, False))


if __name__ == "__main__":
    unittest.main()
