"""Assistant uploads through local MCP and disposable records only."""
import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import json
import os
import random
import sqlite3
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx
from PIL import Image

import files
import server
import store
import test_files
import test_server
from chat import Chats
from store import Refused, Store


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encoded(data):
    return base64.b64encode(data).decode()


def upload(c, chat, shown, data=b"abc", name="a.txt"):
    ref = c.prepare_upload("elm", shown, chat, name, len(data), digest(data))["file"]
    c.append_upload("elm", shown, chat, ref, 0, encoded(data), digest(data))
    c.finish_upload("elm", shown, chat, ref)
    return ref


class Drafts(unittest.TestCase):
    put = test_files.Kept.put

    def setUp(self):
        test_files.Kept.setUp(self)
        self.h = self.chat["elm"]
        self.auth = ("elm", self.now_as["elm"], self.h)
        self.c.tidy()

    def restart(self):
        path = self.s.path
        self.s.close()
        self.s = Store(path, lambda: self.names, lambda: self.now)
        self.c = Chats(self.s, self.now_as.get)
        self.c.tidy()

    def prepare(self, data=b"abc", name="a.txt"):
        return self.c.prepare_upload(*self.auth, name, len(data), digest(data))["file"]

    def append(self, f, offset=0, data=b"abc"):
        return self.c.append_upload(*self.auth, f, offset, encoded(data), digest(data))["offset"]

    def ready(self):
        return upload(self.c, self.h, self.auth[1])

    def obj(self, f):
        return self.c.object_path(self.s._look(lambda db, now: self.c._file(db, f)["stored"]))

    def send(self, *refs, **changes):
        args = dict(chat=self.h, files=list(refs), request_key="one", presented=self.auth[1], text="attached", repeat_reason="new")
        return self.c.contact("elm", "notice", "sample", **(args | changes))

    def test_separate_user_direction_identity_and_registration(self):
        user = self.put()["id"]
        f = self.prepare()
        other = self.c.open("elm", "other")["id"]
        for auth in (("lark", self.now_as["lark"], self.h), ("lark", self.now_as["lark"], self.chat["lark"]),
                     ("elm", None, self.h), ("elm", "stale", self.h), ("elm", self.auth[1], other)):
            if auth[-1] == self.h:
                self.assertRaises(Refused, self.c.prepare_upload, *auth, "a", 1, digest(b"x"))
            self.assertRaises(Refused, self.c.append_upload, *auth, f, 0, "YWJj", digest(b"abc"))
            self.assertRaises(Refused, self.c.abort_upload, *auth, f)
        self.append(f)
        self.now_as["elm"] = "replacement"
        for reg in (self.auth[1], "replacement"):
            self.assertRaises(Refused, self.c.finish_upload, "elm", reg, self.h, f)
        self.now_as["elm"] = self.auth[1]
        self.c.finish_upload(*self.auth, f)
        self.assertEqual([x["id"] for x in self.c.show(self.h)["staged"]], [user])
        for fn in (self.c.original, self.c.unstage):
            self.assertRaises(Refused, fn, f)
        self.assertRaises(Refused, self.c.say, self.h, "user", files=[f])
        self.assertRaises(Refused, self.c.abort_upload, *self.auth, user)
        self.assertRaises(Refused, self.send, user)
        self.assertRaises(Refused, self.send, f, chat=other)
        self.assertRaises(Refused, self.send, f, presented=None)
        self.assertRaises(Refused, self.send, f, request_key=None)
        self.assertRaises(Refused, self.send, f, "F-0" + f[2:])
        self.now_as["elm"] = "replacement"
        for reg in (self.auth[1], "replacement"):
            self.assertRaises(Refused, self.send, f, presented=reg)
        self.assertEqual(self.c.show(self.h)["messages"], [])

    def test_only_canonical_exact_chunks_across_restart(self):
        f = self.prepare(b"abcde")
        for data in ("YR==", "YQ==\n", "", "YQ", "!!!!", "A" * 65540):
            self.assertRaises(Refused, self.c.append_upload, *self.auth, f, 0, data, digest(b"a"))
        self.assertRaises(Refused, self.append, f, True)
        self.assertRaises(Refused, self.append, f, 1)
        self.assertRaises(Refused, self.c.append_upload, *self.auth, f, 0, "YWJj", digest(b"xyz"))
        self.assertEqual(self.append(f), 3)
        self.restart()
        self.assertEqual(self.append(f), 3)
        for offset, data in ((0, b"bad"), (0, b"a"), (1, b"bc"), (3, b"def"), (4, b"e")):
            self.assertRaises(Refused, self.append, f, offset, data)
        self.assertRaises(Refused, self.c.finish_upload, *self.auth, f)
        self.assertEqual(self.append(f, 3, b"de"), 5)
        self.assertEqual(self.append(f), 5)
        self.assertRaises(Refused, self.send, f)
        self.assertEqual(self.c.finish_upload(*self.auth, f), self.c.finish_upload(*self.auth, f))
        self.assertRaises(Refused, self.append, f)
        self.restart()
        sent = self.send(f)
        self.restart()
        self.assertEqual(self.send(f)["message"], sent["message"])
        self.assertRaises(Refused, self.c.abort_upload, *self.auth, f)

    def test_busy_retry(self):
        for at in (0, 3):
            with self.subTest(at=at):
                f = self.prepare(b"abcdef")
                if at:
                    self.append(f)
                data = b"def" if at else b"abc"
                other = sqlite3.connect(self.s.path, isolation_level=None)
                try:
                    other.execute("BEGIN IMMEDIATE")
                    with patch.object(store, "WRITE_WAIT", 0.05):
                        with self.assertRaisesRegex(sqlite3.OperationalError, "locked"):
                            self.append(f, at, data)
                    self.assertEqual(self.obj(f).read_bytes(), b"abcdef"[:at + 3])
                finally:
                    other.close()
                self.assertRaises(Refused, self.append, f, at, b"bad")
                self.assertEqual(self.append(f, at, data), at + 3)
                self.assertEqual(self.obj(f).read_bytes(), b"abcdef"[:at + 3])

    def lost(self, f, at, data, committed=False):
        """The bytes reach the disk, and the call fails before or after its record is committed."""
        real = self.c._run

        def run(work, *args, **kwargs):
            if committed:
                real(work, *args, **kwargs)
            raise sqlite3.OperationalError("database is locked")

        with patch.object(self.c, "_run", side_effect=run):
            self.assertRaises(sqlite3.OperationalError, self.append, f, at, data)

    def test_ambiguous_commit_and_earlier_replay(self):
        for committed in (False, True):
            with self.subTest(committed=committed):
                f = self.prepare(b"abcdef")
                self.append(f)
                self.lost(f, 3, b"def", committed)
                self.assertEqual(self.append(f), 6 if committed else 3)  # an earlier chunk again
                self.assertRaises(Refused, self.append, f, 0, b"bad")
                self.assertEqual(self.append(f, 3, b"def"), 6)
                self.assertEqual(self.append(f, 3, b"def"), 6)
                self.assertEqual(self.obj(f).read_bytes(), b"abcdef")
                self.assertFalse(self.c._pending_chunks)
                self.c.finish_upload(*self.auth, f)
                self.c.abort_upload(*self.auth, f)

    def test_changed_tail_is_never_adopted(self):
        def rewrite(path):
            path.write_bytes(b"abcdeX")

        def shorten(path):
            path.write_bytes(b"abcd")

        def lengthen(path):
            path.write_bytes(b"abcdefg")

        def replace(path):
            path.unlink()
            path.write_bytes(b"abcdef")

        def link(path):
            os.link(path, path.with_name("other"))

        def symlink(path):
            path.rename(path.with_name("moved"))
            path.symlink_to(path.with_name("moved"))

        def restart(path):
            self.restart()

        for change in (rewrite, shorten, lengthen, replace, link, symlink, restart):
            with self.subTest(change=change.__name__):
                f = self.prepare(b"abcdef")
                self.append(f)
                self.lost(f, 3, b"def")
                path = self.obj(f)
                change(path)
                before = path.read_bytes()
                self.assertRaises(Refused, self.append, f, 3, b"def")
                self.assertRaises(Refused, self.append, f)
                self.assertRaises(Refused, self.c.finish_upload, *self.auth, f)
                self.assertEqual(path.read_bytes(), before)
                self.now += files.UPLOADING_FOR + 1

    def test_changed_registration_cannot_retry_tail(self):
        f = self.prepare(b"abcdef")
        self.append(f)
        self.lost(f, 3, b"def")
        self.now_as["elm"] = "replacement"
        for reg in (self.auth[1], "replacement"):
            self.assertRaises(Refused, self.c.append_upload, "elm", reg, self.h, f, 3, encoded(b"def"), digest(b"def"))
        self.now_as["elm"] = self.auth[1]
        self.assertEqual(self.append(f, 3, b"def"), 6)

    def test_reuse_is_extended_once_only(self):
        f, began, seen = self.prepare(), self.now, set()
        for age in range(0, files.UPLOADING_FOR + files.PREPARE_GRACE, 5):
            self.now = began + age
            try:
                self.assertEqual(self.prepare(), f)
            except Refused:
                pass
            seen.add(self.s._look(lambda db, now: db.execute("SELECT expires_at FROM files WHERE id=?", (int(f[2:]),)).fetchone()[0]) - began)
        self.assertEqual(seen, {files.UPLOADING_FOR, files.UPLOADING_FOR + files.PREPARE_GRACE})
        self.now = began + files.UPLOADING_FOR + files.PREPARE_GRACE
        self.assertNotEqual(self.prepare(), f)

    def test_reuse_deadline(self):
        for age in (890, 899):
            with self.subTest(age=age):
                f = self.prepare()
                self.now += age
                self.assertEqual(self.prepare(), f)
                self.now += 20
                self.assertEqual(self.append(f), 3)
                self.c.abort_upload(*self.auth, f)

    def test_expiry_during_create(self):
        f = self.prepare()
        path = self.obj(f)
        real_open, real_sync = os.open, os.fsync

        def expire(name, flags, *args, **kwargs):
            if name == path.name and flags & os.O_CREAT:
                self.now += files.UPLOADING_FOR
                self.c.tidy()
            return real_open(name, flags, *args, **kwargs)

        def fail_file_sync(fd):
            if path.exists():
                raise OSError
            real_sync(fd)

        with patch("files.os.open", side_effect=expire), patch("files.os.fsync", side_effect=fail_file_sync):
            self.assertRaises(Refused, self.append, f)
        # Without waiting for another upload or a restart.
        self.assertFalse(path.exists())
        self.assertFalse(self.s._look(lambda db, now: db.execute(
            "SELECT stored FROM files UNION ALL SELECT stored FROM file_removals").fetchall()))

    def test_digest_crash_expiry_and_corruption(self):
        f = self.prepare()
        self.append(f, data=b"bad")
        self.assertRaises(Refused, self.c.finish_upload, *self.auth, f)
        self.c.abort_upload(*self.auth, f)
        f = self.prepare()
        self.append(f, data=b"a")
        self.obj(f).write_bytes(b"ab")  # crash after fsync, before offset commit
        self.restart()
        self.assertRaises(Refused, self.append, f, 1, b"b")
        self.assertRaises(Refused, self.c.finish_upload, *self.auth, f)
        g = self.ready()
        for corrupt in (b"ab", b"abcd", b"bad", None):
            path = self.obj(g)
            path.unlink() if corrupt is None else path.write_bytes(corrupt)
            self.assertRaises(Refused, self.send, g)
        h = self.ready()
        self.now += files.STAGED_FOR + 1
        self.assertRaises(Refused, self.send, h)
        self.assertRaises(Refused, self.append, f)
        self.restart()
        self.assertFalse(any(p.is_file() for p in self.c.files_at.rglob("*")))

    def test_quota_reservations_and_disk_pressure(self):
        for size in (-1, 0, True, files.ONE + 1):
            self.assertRaises(Refused, self.c.prepare_upload, *self.auth, "a", size, digest(b"a"))
        def reserve(i):
            try:
                return self.prepare(name=f"q{i}.txt")
            except Refused:
                return None
        with patch.object(files, "TOTAL", 6), ThreadPoolExecutor(6) as pool:
            refs = list(filter(None, pool.map(reserve, range(9))))
            self.assertEqual(len(refs), 2)
            self.assertRaises(Refused, self.put)
        with patch("files.shutil.disk_usage", return_value=SimpleNamespace(free=files.SPARE + 5)):
            self.assertRaises(Refused, self.append, refs[0])
            self.assertRaises(Refused, self.prepare, name="low.txt")
        for i in range(3):
            self.prepare(name=f"s{i}.txt")
        self.assertRaises(Refused, self.prepare, name="sixth.txt")
        self.assertTrue(self.put())
        with ThreadPoolExecutor(4) as pool:
            self.assertEqual(list(pool.map(self.append, [refs[0]] * 4)), [3] * 4)
        self.c.finish_upload(*self.auth, refs[0])
        with patch("files.shutil.disk_usage", return_value=SimpleNamespace(free=0)):
            self.assertRaises(Refused, self.send, refs[0])

    def test_atomic_contact_rollback_concurrent_replay_and_revoke(self):
        a, b = self.ready(), self.ready()
        self.s._run(lambda db, now: db.execute("CREATE TRIGGER fail BEFORE INSERT ON file_sends BEGIN SELECT RAISE(ABORT,'fail'); END"))
        self.assertRaises(sqlite3.IntegrityError, self.send, a, b)
        for table in ("contacts", "messages", "file_events", "file_grants", "file_sends"):
            self.assertEqual(self.s._look(lambda db, now: db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]), 0)
        self.s._run(lambda db, now: db.execute("DROP TRIGGER fail"))
        with ThreadPoolExecutor(5) as pool:
            results = list(pool.map(lambda _: self.send(a, b), range(5)))
        self.assertEqual(len({r["message"] for r in results}), 1)
        self.assertEqual(sum(bool(r.get("replayed")) for r in results), 4)
        self.assertEqual(len(self.c.show(self.h)["messages"]), 1)
        for refs in ([b, a], [a], [self.ready()]):
            self.assertRaises(Refused, self.send, *refs)
        self.assertRaises(Refused, self.send, a, b, text="changed")
        self.assertRaises(Refused, self.send, a, b, request_key="two")
        self.c.share(a, "elm", False)
        self.c.delete(b)
        self.assertTrue(self.send(a, b)["replayed"])
        self.assertEqual(self.c.attachments("elm", presented=self.auth[1])["total"], 0)
        self.now_as["elm"] = "new"
        # Same valid actor after re-registration still gets its exact replay receipt without re-granting file access.
        replayed = self.send(a, b, presented="new")
        self.assertEqual((replayed["replayed"], replayed["message"]), (True, results[0]["message"]))
        self.assertEqual(self.c.attachments("elm", presented="new")["total"], 0)
        # Stale registration, missing registration, another actor, or a mismatched payload are still refused.
        self.assertRaises(Refused, self.send, a, b, presented=self.auth[1])
        self.assertRaises(Refused, self.send, a, b, presented=None)
        self.assertRaises(Refused, self.send, a, b, presented="new", text="tampered")
        self.assertRaises(Refused, self.c.contact, "lark", "notice", "sample", "attached",
                          chat=self.h, files=[a, b], request_key="one", presented=self.now_as["lark"], repeat_reason="new")

    def test_reply_rollback_preserves_pending_message_and_exact_key(self):
        f = self.ready()
        self.c.say(self.h, "send")
        def reply(refs, text="answer"):
            return self.c.reply("elm", self.h, [1], text, "answered", files=refs, request_key="one", presented=self.auth[1])
        self.assertRaises(Refused, reply, [f, self.put()["id"]])
        self.assertEqual(self.c.read(self.h)["waiting"][0]["id"], 1)
        self.assertEqual(reply([f])["message"], reply([f])["message"])
        self.assertRaises(Refused, reply, [f], "other")
        self.assertRaises(Refused, self.send, f)
        self.assertEqual(len(self.c.show(self.h)["messages"]), 2)

    def test_contact_uses_actual_task_destination_and_respects_suppression(self):
        other = self.c.open("elm", "task")["id"]
        self.c.say(other, "work")
        from datetime import datetime, timezone
        task = self.c.reply("elm", other, [1], "ok", "taking", "work", "done",
                            datetime.fromtimestamp(self.now + 600, timezone.utc))["task"]["id"]
        f = self.ready()
        self.assertRaises(Refused, self.send, f, ref=task)
        self.assertEqual(len(self.c.show(other)["messages"]), 2)
        self.c.contact("elm", "notice", "sample", "existing", chat=self.h)
        self.assertFalse(self.send(f, repeat_reason="")["proceed"])
        self.assertTrue(self.send(f)["proceed"])

    def test_changed_holder_and_suspended_registration(self):
        h = self.c.open("elm", "will move")["id"]
        f = upload(self.c, h, self.auth[1])
        self.s._run(lambda db, now: db.execute("UPDATE chats SET who='lark' WHERE id=?", (int(h[2:]),)))
        self.assertRaises(Refused, self.send, f, chat=h)
        for me in self.names:
            self.assertRaises(Refused, self.c.abort_upload, me, self.now_as[me], h, f)
        self.now_as.clear()
        self.assertRaises(Refused, self.prepare)

    def test_original_web_rows_survive_schema_upgrade(self):
        sent = self.put()["id"]
        self.c.say(self.h, "old", files=[sent])
        waiting = self.put()["id"]
        self.s.close()
        with self.s._connect() as db:
            db.execute("DROP TABLE file_sends")
            for column in ("source", "received", "stride", "ready"):
                db.execute(f"ALTER TABLE files DROP COLUMN {column}")
        db.close()
        self.restart()
        self.assertEqual(self.c.attachment("elm", sent, presented=self.auth[1])[1], "words")
        self.assertEqual(self.c.show(self.h)["staged"][0]["id"], waiting)
        self.assertRaises(Refused, self.send, waiting)
        self.c.say(self.h, "after upgrade", files=[waiting])
        # A completed assistant row from an earlier staged schema migrates back to uploading+ready=1.
        draft = self.ready()
        self.s._run(lambda db, now: db.execute("UPDATE files SET state='staged',ready=0 WHERE id=?", (int(draft[2:]),)))
        self.restart()
        row = self.s._look(lambda db, now: dict(db.execute("SELECT state,ready FROM files WHERE id=?", (int(draft[2:]),)).fetchone()))
        self.assertEqual(row, {"state": "uploading", "ready": 1})
        self.assertTrue(self.send(draft)["proceed"])

    def test_abort_and_invalid_picture(self):
        f = self.c.prepare_upload(*self.auth, "bad.png", 3, digest(b"abc"))["file"]
        self.append(f)
        self.assertRaises(Refused, self.c.finish_upload, *self.auth, f)
        for draft in (f, self.ready()):
            path = self.obj(draft)
            self.c.abort_upload(*self.auth, draft)
            self.assertFalse(path.exists())
            self.assertRaises(Refused, self.send, draft)

    def test_completed_draft_stays_uploading_and_hidden_from_legacy_queries(self):
        f = self.ready()
        row = self.s._look(lambda db, now: dict(db.execute("SELECT state,source,ready,message FROM files WHERE id=?", (int(f[2:]),)).fetchone()))
        self.assertEqual(row, {"state": "uploading", "source": "assistant", "ready": 1, "message": None})
        # Even without knowing the `source` or `ready` columns, legacy queries ignore state='uploading'.
        legacy = self.s._look(lambda db, now: db.execute(
            "SELECT id FROM files WHERE state IN ('attached','deleted') OR state='staged'").fetchall())
        self.assertEqual(legacy, [])

    def test_replay_survives_archive_reregistration_and_owner_change_for_reply_and_contact(self):
        from datetime import datetime, timezone
        for scenario in ("archive", "rereg", "owner_change"):
            with self.subTest(scenario=scenario):
                h = self.c.open("elm", f"replay-{scenario}")["id"]
                self.c.say(h, "need file")
                mid = self.c.read(h)["waiting"][-1]["id"]
                dest = self.c.open("elm", f"dest-{scenario}", message=mid)["id"]
                # Also create a task in h to test ref=task contact routing and replay after move/reassignment.
                self.c.say(h, "make task")
                tmid = self.c.read(h)["waiting"][-1]["id"]
                task = self.c.reply("elm", h, [tmid], "taking", "taking", f"work-{scenario}", "done",
                                    datetime.fromtimestamp(self.now + 600, timezone.utc))["task"]["id"]
                fr = upload(self.c, h, self.now_as["elm"], b"rep", "rep.txt")
                fc = upload(self.c, h, self.now_as["elm"], b"con", "con.txt")
                rep_args = dict(chat=h, messages=[mid], text="reply with file", result="taking", title=f"t-{scenario}",
                                done_when="done", next_check=datetime.fromtimestamp(self.now + 600, timezone.utc),
                                destination=dest, files=[fr], request_key=f"rep-{scenario}")
                con_args = dict(kind="question", about=f"about-{scenario}", text="contact with file", ref=task,
                                chat=h, asks="answer", files=[fc], request_key=f"con-{scenario}")
                rep = self.c.reply("elm", **rep_args, presented=self.now_as["elm"])
                con = self.c.contact("elm", **con_args, presented=self.now_as["elm"])
                # Revoke one file and delete the other; replay must preserve both.
                self.c.share(fr, "elm", False)
                self.c.delete(fc)
                old_reg = self.now_as["elm"]
                if scenario == "archive":
                    self.c.change("user", h, archived=True, anyway=True)
                elif scenario == "rereg":
                    self.now_as["elm"] = f"elm-new-{scenario}"
                elif scenario == "owner_change":
                    self.s._run(lambda db, now: db.execute("UPDATE chats SET who='lark' WHERE id=?", (int(h[2:]),)))
                    self.s._run(lambda db, now: db.execute("UPDATE tasks SET worker='lark',holder='lark' WHERE id=?", (int(task[2:]),)))
                msg_count = self.s._look(lambda db, now: db.execute("SELECT COUNT(*) FROM messages").fetchone()[0])
                con_count = self.s._look(lambda db, now: db.execute("SELECT COUNT(*) FROM contacts").fetchone()[0])
                ver_before = self.s.changes.version()
                sig_before = self.c.view_signals([int(h[2:])])[h]
                rep2 = self.c.reply("elm", **rep_args, presented=self.now_as["elm"])
                con2 = self.c.contact("elm", **con_args, presented=self.now_as["elm"])
                self.assertEqual(rep2, {"chat": h, "message": rep["message"], "replayed": True})
                self.assertEqual(con2, {"chat": h, "message": con["message"], "proceed": True, "contact": con["contact"], "replayed": True})
                # No new effect, no signal/wait bump, revocations and deletions preserved.
                self.assertEqual(self.s._look(lambda db, now: db.execute("SELECT COUNT(*) FROM messages").fetchone()[0]), msg_count)
                self.assertEqual(self.s._look(lambda db, now: db.execute("SELECT COUNT(*) FROM contacts").fetchone()[0]), con_count)
                self.assertEqual((self.s.changes.version(), self.c.view_signals([int(h[2:])])[h]), (ver_before, sig_before))
                self.assertRaises(Refused, self.c.attachment, "elm", fr, 0, self.now_as["elm"])
                self.assertEqual(self.s._look(lambda db, now: db.execute("SELECT state FROM files WHERE id=?", (int(fc[2:]),)).fetchone()[0]), "deleted")
                # Cross-actor, wrong key, wrong destination/ref/text, wrong endpoint, stale/missing auth all fail closed.
                self.assertRaises(Refused, self.c.reply, "lark", **rep_args, presented=self.now_as["lark"])
                self.assertRaises(Refused, self.c.contact, "lark", **con_args, presented=self.now_as["lark"])
                self.assertRaises(Refused, self.c.reply, "elm", **(rep_args | {"destination": h}), presented=self.now_as["elm"])
                self.assertRaises(Refused, self.c.contact, "elm", **(con_args | {"ref": ""}), presented=self.now_as["elm"])
                self.assertRaises(Refused, self.c.contact, "elm", "notice", "other", "other", chat=h, files=[fr],
                                  request_key=f"rep-{scenario}", presented=self.now_as["elm"])
                self.assertRaises(Refused, self.c.reply, "elm", **rep_args, presented="stale-reg")
                self.assertRaises(Refused, self.c.contact, "elm", **con_args, presented=None)
                if scenario == "rereg":
                    self.assertRaises(Refused, self.c.reply, "elm", **rep_args, presented=old_reg)
                    self.now_as["elm"] = old_reg

    def test_prepare_reuse_and_slot_unblocking_without_leaking_or_deleting_others(self):
        # Concurrent lost prepare_upload retries safely reuse the same untouched draft.
        with ThreadPoolExecutor(6) as pool:
            refs = list(pool.map(lambda _: self.prepare(b"abc", "same.txt"), range(6)))
        self.assertEqual(len(set(refs)), 1)
        f = refs[0]
        # A crashed draft with bytes on disk while received==0 is not reused.
        self.obj(f).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.obj(f).write_bytes(b"a")
        f2 = self.prepare(b"abc", "same.txt")
        self.assertNotEqual(f2, f)
        self.c.abort_upload(*self.auth, f)
        self.c.abort_upload(*self.auth, f2)
        # Once chunks start arriving, prepare_upload allocates a distinct draft instead of reusing.
        first = self.prepare(b"abc", "dup.txt")
        self.append(first)
        second = self.prepare(b"abc", "dup.txt")
        self.assertNotEqual(first, second)
        self.c.abort_upload(*self.auth, first)
        self.c.abort_upload(*self.auth, second)
        # Fill all 5 slots as elm on a branch, then verify unblocking on owner change, re-registration, and expiry.
        h = self.c.open("elm", "slot-branch")["id"]
        elm_drafts = [upload(self.c, h, self.now_as["elm"], f"d{i}".encode(), f"d{i}.txt") for i in range(files.PER_MESSAGE)]
        self.assertRaises(Refused, self.c.prepare_upload, "elm", self.now_as["elm"], h, "over.txt", 2, digest(b"xx"))
        # Re-registration unblocks elm's new registration without deleting or exposing old registration's drafts.
        old_reg = self.now_as["elm"]
        self.now_as["elm"] = "elm-rereg"
        rereg_draft = self.c.prepare_upload("elm", self.now_as["elm"], h, "fresh.txt", 2, digest(b"yy"))["file"]
        self.assertNotIn(rereg_draft, elm_drafts)
        for old in elm_drafts:
            self.assertTrue(self.obj(old).exists())
            self.assertRaises(Refused, self.c.abort_upload, "elm", self.now_as["elm"], h, old)
        self.c.abort_upload("elm", self.now_as["elm"], h, rereg_draft)
        self.now_as["elm"] = old_reg
        # Owner change unblocks lark without exposing or deleting elm's drafts.
        self.s._run(lambda db, now: db.execute("UPDATE chats SET who='lark' WHERE id=?", (int(h[2:]),)))
        lark_draft = self.c.prepare_upload("lark", self.now_as["lark"], h, "lark.txt", 2, digest(b"zz"))["file"]
        self.assertNotIn(lark_draft, elm_drafts)
        for old in elm_drafts:
            self.assertTrue(self.obj(old).exists())
            self.assertRaises(Refused, self.c.abort_upload, "lark", self.now_as["lark"], h, old)
            self.assertRaises(Refused, self.c.contact, "lark", "notice", "steal", "x", chat=h,
                              files=[old], request_key=f"steal-{old}", presented=self.now_as["lark"])
        self.c.abort_upload("lark", self.now_as["lark"], h, lark_draft)
        # Expiry cleans up all stale drafts and frees quota.
        self.now += files.STAGED_FOR + 1
        self.c.tidy()
        self.assertFalse(any(p.is_file() for p in self.c.files_at.rglob("*")))

    def test_active_progress_extends_deadline_up_to_hard_cap_and_20mib_under_3s(self):
        import time, tracemalloc
        # 1) Sequential 48KiB chunks advancing 3s/chunk pass 15m (900s) and succeed.
        chunk = b"a" * files.CHUNK
        b64_chunk, sha_chunk = encoded(chunk), digest(chunk)
        count = 320  # 320 * 3s = 960s > UPLOADING_FOR (900s)
        h_all = hashlib.sha256()
        for _ in range(count):
            h_all.update(chunk)
        f = self.c.prepare_upload(*self.auth, "steady.bin", files.CHUNK * count, h_all.hexdigest())["file"]
        for i in range(count):
            self.now += 3
            self.assertEqual(self.c.append_upload(*self.auth, f, i * files.CHUNK, b64_chunk, sha_chunk)["offset"], (i + 1) * files.CHUNK)
        self.c.finish_upload(*self.auth, f)
        self.c.abort_upload(*self.auth, f)
        # 2) Idle upload without progress still expires after UPLOADING_FOR.
        idle = self.prepare(b"abcdef", "idle.bin")
        self.append(idle, 0, b"abc")
        self.now += files.UPLOADING_FOR + 1
        self.assertRaises(Refused, self.append, idle, 3, b"def")
        # 3) Even with steady progress, upload cannot exceed UPLOADING_MAX from created_at.
        capped = self.prepare(b"a" * 40, "capped.bin")
        step = files.UPLOADING_FOR - 60  # 14 minutes per chunk (< 15m idle, crosses 2h cap at step 9)
        hit_cap = False
        for i in range(20):
            self.now += step
            try:
                self.append(capped, i * 2, b"aa")
            except Refused:
                hit_cap = True
                break
        self.assertTrue(hit_cap)
        self.assertGreaterEqual(self.now - (1_700_000_000 + 320 * 3 + files.UPLOADING_FOR + 1), files.UPLOADING_MAX)
        # 4) Full 20MiB synthetic upload in 48KiB chunks completes well under 3s with bounded memory.
        n_full, rem = divmod(files.ONE, files.CHUNK)
        pattern = b"\x00\x01\x02\x03" * (files.CHUNK // 4)
        rem_bytes = b"\x04" * rem
        h20 = hashlib.sha256()
        for _ in range(n_full):
            h20.update(pattern)
        if rem:
            h20.update(rem_bytes)
        sha20 = h20.hexdigest()
        b64_pat, sha_pat = encoded(pattern), digest(pattern)
        b64_rem, sha_rem = encoded(rem_bytes), digest(rem_bytes)
        t0 = time.monotonic()
        big = self.c.prepare_upload(*self.auth, "big20.bin", files.ONE, sha20)["file"]
        for i in range(n_full):
            self.c.append_upload(*self.auth, big, i * files.CHUNK, b64_pat, sha_pat)
        if rem:
            self.c.append_upload(*self.auth, big, n_full * files.CHUNK, b64_rem, sha_rem)
        tracemalloc.start()
        self.c.finish_upload(*self.auth, big)
        _, peak_finish = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        tracemalloc.start()
        sent = self.send(big, request_key="big20")
        _, peak_send = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        elapsed = time.monotonic() - t0
        self.assertTrue(sent["proceed"])
        self.assertLess(elapsed, 3.0, f"20MiB upload+finish+send took {elapsed:.2f}s")
        self.assertLess(peak_finish, 1024 * 1024, f"finish_upload buffered {peak_finish} bytes")
        self.assertLess(peak_send, 1024 * 1024, f"send buffered {peak_send} bytes")
        # Streaming download verification also stays bounded in memory.
        stored = self.s._look(lambda db, now: self.c._file(db, big)["stored"])
        tracemalloc.start()
        with self.c.open_verified_original(stored, files.ONE, sha20) as handle:
            self.assertEqual(handle.tell(), 0)
            self.assertEqual(len(handle.read(16)), 16)
        _, peak_open = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        self.assertLess(peak_open, 1024 * 1024, f"open_verified_original buffered {peak_open} bytes")

    def test_hidden_draft_leaves_view_signals_and_wait_quiet_until_sent(self):
        cid = int(self.h[2:])
        self.c.show(self.h)
        v0, s0 = self.s.changes.version(), self.c.view_signals([cid])[self.h]
        f = self.prepare(b"hidden", "hidden.txt")
        self.assertEqual((self.s.changes.version(), self.c.view_signals([cid])[self.h]), (v0, s0))
        self.append(f, 0, b"hidden")
        self.assertEqual((self.s.changes.version(), self.c.view_signals([cid])[self.h]), (v0, s0))
        self.c.finish_upload(*self.auth, f)
        self.assertEqual((self.s.changes.version(), self.c.view_signals([cid])[self.h]), (v0, s0))
        # Aborting or expiring a hidden draft stays quiet too.
        g = self.prepare(b"drop", "drop.txt")
        self.c.abort_upload(*self.auth, g)
        self.assertEqual((self.s.changes.version(), self.c.view_signals([cid])[self.h]), (v0, s0))
        h = self.prepare(b"exp", "exp.txt")
        self.now += files.UPLOADING_FOR + 1
        self.c.tidy(quiet=True)
        self.assertEqual((self.s.changes.version(), self.c.view_signals([cid])[self.h]), (v0, s0))
        # Publishing the draft on a real message DOES update both view_signals and changes.version.
        sent = self.send(f, request_key="pub")
        self.assertTrue(sent["proceed"])
        self.assertNotEqual(self.s.changes.version(), v0)
        self.assertNotEqual(self.c.view_signals([cid])[self.h], s0)

    def test_slow_io_does_not_block_writer_lock_and_storage_errors_hide_paths(self):
        import os, threading, time
        with patch("files.shutil.disk_usage", side_effect=PermissionError(13, "Permission denied", str(self.c.files_at))):
            with self.assertRaises(Refused) as err:
                self.prepare(b"abc", "err.txt")
            self.assertNotIn(str(self.c.files_at), str(err.exception))
        with patch.object(self.c, "_folders", side_effect=PermissionError(13, "Permission denied", str(self.c.files_at))):
            with self.assertRaises(Refused) as err:
                self.prepare(b"abc", "err2.txt")
            self.assertNotIn(str(self.c.files_at), str(err.exception))
        # Slow disk fsync during append_upload must not hold the global SQLite write lock.
        f = self.prepare(b"x" * 1024, "slow.bin")
        real_fsync = os.fsync
        entered = threading.Event()
        def slow_fsync(fd):
            entered.set()
            time.sleep(0.25)
            return real_fsync(fd)
        with patch("files.os.fsync", side_effect=slow_fsync):
            worker = threading.Thread(target=self.append, args=(f, 0, b"x" * 1024))
            worker.start()
            self.assertTrue(entered.wait(2))
            t0 = time.monotonic()
            self.c.say(self.h, "unblocked user say")
            blocked = time.monotonic() - t0
            worker.join(5)
            self.assertFalse(worker.is_alive())
        self.assertLess(blocked, 0.1, f"concurrent say() waited {blocked:.3f}s behind slow append fsync")


class Transport(unittest.TestCase):
    setUpClass = classmethod(test_server.Live.setUpClass.__func__)
    call, ok, browser = test_server.Live.call, test_server.Live.ok, test_server.Live.browser

    def test_sdk_to_browser_and_replay(self):
        chat = self.ok("elm", "open_chat", title="photo")["id"]
        client = self.browser()
        client.post("/api/say/" + chat, headers={"Origin": self.url}, json={"text": "photo", "cards": []}).raise_for_status()
        msg = self.ok("elm", "read_chat", chat=chat)["waiting"][-1]["id"]
        data = test_files.png()
        f = self.ok("elm", "prepare_upload", chat=chat, filename="img.png", size=len(data), sha256=digest(data))["file"]
        args = dict(chat=chat, file=f)
        self.assertTrue(self.call("lark", ("abort_upload", args))[0].isError)
        self.ok("elm", "append_upload", **args, offset=0, data=encoded(data), sha256=digest(data))
        self.ok("elm", "finish_upload", **args)
        path = "/files/" + f
        self.assertEqual(client.get(path).status_code, 404)
        self.assertNotIn("staged", client.get("/api/chats/" + chat).json())
        send = dict(chat=chat, files=[f], request_key="one", messages=[msg], result="answered", text="image")
        reply = self.ok("elm", "reply", **send)
        self.assertEqual(self.ok("elm", "reply", **send)["message"], reply["message"])
        self.assertTrue(self.call("elm", ("reply", send | {"text": "changed"}))[0].isError)
        self.assertTrue(self.call("lark", ("read_attachment", {"file": f}))[0].isError)
        for suffix in ("", "/thumb", "/preview"):
            self.assertEqual(httpx.get(self.url + path + suffix).status_code, 303)
            r = client.get(path + suffix)
            self.assertEqual((r.status_code, r.content, r.headers["cache-control"]), (200, data, "private, no-store"))
        client.post("/api/delete/" + f, headers={"Origin": self.url}, json={}).raise_for_status()
        self.assertTrue(self.ok("elm", "reply", **send)["replayed"])
        self.assertEqual(client.get(path + "/thumb").status_code, 404)

    def test_measured_local_jpeg(self):
        # Actual byte counts on both sides of the loopback HTTP endpoint.
        pixels = random.Random(42).randbytes(1024 * 768 * 3)
        target = io.BytesIO()
        Image.frombytes("RGB", (1024, 768), pixels).save(target, "JPEG", quality=85)
        data = target.getvalue()
        chat = self.ok("elm", "open_chat", title="transport")["id"]
        headers = {"Authorization": "Bearer " + test_server.TEST_TOKENS["elm"], "Accept": "application/json, text/event-stream"}
        client = httpx.Client(base_url=self.url, headers=headers)
        self.addCleanup(client.close)
        bodies, responses = [], []

        def tool(name, **args):
            message = dict(jsonrpc="2.0", id=len(bodies) + 1, method="tools/call", params=dict(name=name, arguments=dict(chat=chat, **args)))
            r = client.post("/mcp", json=message)
            r.raise_for_status()
            bodies.append(len(r.request.content))
            responses.append(len(r.content))
            self.assertEqual(int(r.request.headers["Content-Length"]), bodies[-1])
            result = r.json()["result"]
            self.assertFalse(result.get("isError"), result["content"][0]["text"][:120])
            return json.loads(result["content"][0]["text"])

        ref = tool("prepare_upload", filename="sample.jpg", size=len(data), sha256=digest(data))["file"]
        for offset in range(0, len(data), files.CHUNK):
            chunk = data[offset:offset + files.CHUNK]
            sent = tool("append_upload", file=ref, offset=offset, data=encoded(chunk), sha256=digest(chunk))
            self.assertEqual(sent["offset"], offset + len(chunk))
        self.assertEqual(tool("finish_upload", file=ref)["sha256"], digest(data))
        self.assertTrue(tool("contact_user", kind="notice", about="sample", text="image", files=[ref], request_key="jpeg")["proceed"])
        self.assertTrue(65536 < max(bodies) < server.MCP_BODY)
        web = self.browser()
        self.assertEqual(web.get("/files/" + ref + "/preview").content, data)
        self.assertEqual(web.get("/files/" + ref).content, data)
        print("Synthetic JPEG bytes, calls, request bytes, peak body, response bytes:",
              len(data), len(bodies), sum(bodies), max(bodies), sum(responses))

    def test_body_limits_before_dispatch(self):
        async def run(headers, frames):
            async def receive():
                part = frames.pop(0)
                return {"type": "http.request", "body": part, "more_body": bool(frames)}
            body, again = await server.mcp_body([(b"content-length", n) for n in headers], receive)
            self.assertEqual((await again())["body"], body)
            return body
        self.assertRaises(OverflowError, asyncio.run, run([str(server.MCP_BODY + 1).encode()], []))
        self.assertRaises(OverflowError, asyncio.run, run([], [bytes(server.MCP_BODY), b"x"]))
        for headers in ([b"1"], [b"3"], [b"-1"], [b"2", b"2"]):
            self.assertRaises(ValueError, asyncio.run, run(headers, [b"a", b"b"]))
        self.assertEqual(asyncio.run(run([], [b"a", b"b"])), b"ab")
        changes = [dict(assistant=f"test{i}", seen="x" * 64, picture="A" * 65536) for i in range(50)]
        body = json.dumps(dict(jsonrpc="2.0", id=1, method="tools/call", params=dict(name="propose_looks", arguments=dict(changes=changes)))).encode()
        self.assertEqual(asyncio.run(run([str(len(body)).encode()], [body])), body)
        headers = {"Authorization": "Bearer " + test_server.TEST_TOKENS["elm"]}
        self.assertEqual(httpx.post(self.url + "/mcp", headers=headers, content=iter([bytes(server.MCP_BODY), b"x"])).status_code, 413)
