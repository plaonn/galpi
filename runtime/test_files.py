"""Attached files: who may read which, what is taken in, and what the limits do. Everything here is made up."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import socket
import sqlite3
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
from urllib.parse import quote, urlsplit
import zlib

import httpx
from starlette.testclient import TestClient

import files
import images
import test_images
from chat import Chats
from steps import Steps
from web import Web
from store import Refused, Store
import test_server

NAME = "비밀-계획.txt"  # must show up nowhere for one who was not given the file


def png(width=2, height=2, padding=0):
    """A real small picture, or with other numbers a header that claims a huge one."""
    chunk = lambda kind, data: struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    rows = zlib.compress(b"".join(b"\0" + b"\x80\x20\x20" * 2 for _ in range(2)))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)) + chunk(b"IDAT", rows)
            + (chunk(b"tEXt", b"x" * padding) if padding else b"") + chunk(b"IEND", b""))


class Kept(unittest.TestCase):
    """The storage itself, with a clock of its own."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.now = 1_700_000_000
        self.names = {"elm", "lark"}
        self.s = Store(Path(folder.name) / "db", lambda: self.names, lambda: self.now)
        self.now_as = {"elm": "elm, first", "lark": "lark, first"}  # the registration each name stands for
        self.c = Chats(self.s, lambda who: self.now_as.get(who))
        self.chat = {x["who"]: x["id"] for x in self.c.state()["chats"]}

    def readable(self, who, ref, offset=0):
        return self.c.attachment(who, ref, offset, self.now_as.get(who))

    def listed(self, who, chat=""):
        return self.c.attachments(who, chat, self.now_as.get(who))

    def put(self, name="a.txt", data=b"words", chat=None):
        held = self.c.reserve(chat or self.chat["elm"], name, len(data))
        self.c.part_path(held["stored"]).write_bytes(data)
        return self.c.stage(held)

    def on_disk(self):
        return sorted(p.name for p in self.c.files_at.rglob("*") if p.is_file())

    def said(self):
        return [m["text"] for m in self.c.show(self.chat["elm"])["messages"]]

    def test_all_go_on_the_message_or_nothing_is_said(self):
        a, b = self.put(), self.put("b.txt")
        for refs, text in (([a["id"], "F-999"], "함께"), ([a["id"], a["id"]], "함께"), ([a["id"], b["id"]], "ghp_" + "a" * 36)):
            with self.assertRaises(Refused):
                self.c.say(self.chat["elm"], text, files=refs)
        for refs in ("F-1", [1], [None], ["F-99999999999999999999999"]):
            with self.assertRaises(Refused):
                self.c.say(self.chat["elm"], "함께", files=refs)
        self.assertEqual((self.said(), [f["id"] for f in self.c.show(self.chat["elm"])["staged"]]), ([], [a["id"], b["id"]]))
        with self.assertRaises(Refused):  # not from another conversation
            self.c.say(self.chat["lark"], "함께", files=[a["id"]])
        self.c.say(self.chat["elm"], "함께", files=[a["id"], b["id"]])
        shown = self.c.show(self.chat["elm"])
        self.assertEqual(([f["readers"] for f in shown["messages"][0]["files"]], "staged" in shown), ([["elm"], ["elm"]], False))
        with self.assertRaises(Refused):  # sent once
            self.c.say(self.chat["elm"], "또", files=[a["id"]])

    def test_a_small_picture_is_kept_only_for_a_waiting_picture_and_goes_with_it(self):
        picture, other = self.put("a.png", png()), self.put()
        stored = lambda ref: self.s._look(lambda db, now: db.execute("SELECT stored FROM files WHERE id=?", (int(ref[2:]),)).fetchone()[0])
        for data in (png(), b"<svg onload=x>", test_images.BASE + b"x" * files.THUMB, b""):
            with self.assertRaises(Refused):
                self.c.set_thumbnail(picture["id"], data)
        with self.assertRaises(Refused):
            self.c.set_thumbnail(other["id"], test_images.BASE)
        self.assertNotIn("thumb", self.c.show(self.chat["elm"])["staged"][0])
        self.c.set_thumbnail(picture["id"], test_images.BASE)
        self.assertTrue(self.c.show(self.chat["elm"])["staged"][0]["thumb"])
        name = stored(picture["id"])
        self.assertEqual(self.c.read_thumbnail(name), images.bare_jpeg(test_images.BASE, files.THUMB_SIDE))
        self.assertEqual(self.c.thumb_path(name).stat().st_mode & 0o777, 0o600)
        self.c.say(self.chat["elm"], "함께", files=[picture["id"]])
        with self.assertRaises(Refused):  # not changed after it was sent
            self.c.set_thumbnail(picture["id"], test_images.BASE)
        self.c.delete(picture["id"])
        self.assertFalse(self.c.thumb_path(name).exists())
        for end in (self.c.unstage, lambda _: (setattr(self, "now", self.now + 30 * 86400), self.c.tidy())):
            waiting = self.put("b.png", png())
            self.c.set_thumbnail(waiting["id"], test_images.BASE)
            name = stored(waiting["id"])
            end(waiting["id"])
            self.assertFalse(self.c.thumb_path(name).exists())

    def test_the_assistant_of_the_upload_is_fixed(self):
        a = self.put()
        self.s._run(lambda db, now: db.execute("UPDATE chats SET who='lark' WHERE who='elm' AND NOT base") )
        branch = self.c.open("elm", "갈래")["id"]
        b = self.put(chat=branch)
        self.s._run(lambda db, now: db.execute("UPDATE chats SET who='lark' WHERE id=?", (int(branch[2:]),)))
        with self.assertRaisesRegex(Refused, "바뀌었습니다"):
            self.c.say(branch, "함께", files=[b["id"]])
        self.assertEqual(self.listed("lark"), {"total": 0, "files": []})
        self.c.say(self.chat["elm"], "이건 그대로", files=[a["id"]])

    def test_a_step_and_its_task_can_follow_without_transferring_a_file_grant(self):
        from datetime import datetime, timezone
        branch = self.c.open("elm", "갈래")["id"]
        f = self.put(NAME, chat=branch)["id"]
        self.c.say(branch, "첨부 확인", files=[f])
        message = self.c.read(branch)["waiting"][0]["id"]
        task = self.c.reply("elm", branch, [message], "네", "taking", "확인", "결과",
                            datetime.fromtimestamp(self.now + 600, timezone.utc))["task"]["id"]
        step = self.c.about(task)["home_step"]
        self.s.reassign("elm", task, "lark", "교체", "진행")
        self.assertEqual(self.c.steps("lark", branch)["steps"][0]["step"], step)
        with self.assertRaises(Refused):
            self.c.steps("elm", branch)
        with self.assertRaisesRegex(Refused, files.NOT_YOURS):
            self.readable("lark", f)
        self.assertEqual(self.readable("elm", f)[1], "words")
        self.c.share(f, "lark", True)
        self.assertEqual(self.readable("lark", f)[1], "words")

    def test_a_changed_or_taken_away_assistant_gets_nothing_with_the_conversation(self):
        branch = self.c.open("elm", "갈래")["id"]
        a = self.put(NAME, chat=branch)
        self.c.say(branch, "이 파일을 봐 줘", files=[a["id"]])
        self.assertEqual(self.c.read(branch, me="elm", presented=self.now_as["elm"])["waiting"][0]["files"], [{"id": a["id"], "name": NAME, "size": 5, "kind": "text", "content": hashlib.sha256(b"words").hexdigest()[:32]}])
        self.s._run(lambda db, now: db.execute("UPDATE chats SET who='lark',title='새 이름' WHERE id=?", (int(branch[2:]),)))
        for seen in (self.c.read(branch, me="lark", presented=self.now_as["lark"]), self.c.context("lark", branch, presented=self.now_as["lark"]), self.c.mine("lark"), self.c.waiting("lark"),
                     self.listed("lark"), self.listed("lark", branch), self.c.read(branch)):
            self.assertNotIn(NAME, json.dumps(seen, ensure_ascii=False))
            self.assertNotIn('"F-1"', json.dumps(seen, ensure_ascii=False))
        with self.assertRaisesRegex(Refused, files.NOT_YOURS):
            self.readable("lark", a["id"])
        self.assertEqual(self.readable("elm", a["id"])[1], "words")  # still the one it was given to
        self.assertEqual(self.listed("elm")["files"][0].get("chat"), None)  # which conversation it is now is not elm's to know

    def test_only_the_user_adds_and_takes_away_one_file_at_a_time(self):
        a, b = self.put(), self.put("b.txt")
        with self.assertRaises(Refused):
            self.c.share(a["id"], "lark", True)  # not sent yet
        self.c.say(self.chat["elm"], "함께", files=[a["id"], b["id"]])
        with self.assertRaises(Refused):
            self.c.share(a["id"], "nobody", True)
        self.assertEqual(self.c.share(a["id"], "lark", True)["readers"], ["elm", "lark"])
        self.assertEqual([f["id"] for f in self.listed("lark")["files"]], [a["id"]])
        self.assertEqual(self.readable("lark", a["id"])[1], "words")
        with self.assertRaises(Refused):
            self.readable("lark", b["id"])
        self.assertEqual(self.c.share(a["id"], "lark", False)["readers"], ["elm"])
        with self.assertRaisesRegex(Refused, files.NOT_YOURS):
            self.readable("lark", a["id"])
        self.assertEqual(self.c.share(a["id"], "elm", False)["readers"], [])  # the first one too
        with self.assertRaises(Refused):
            self.readable("elm", a["id"])
        self.assertEqual([f["id"] for f in self.c.read(self.chat["elm"], me="elm", presented=self.now_as["elm"])["waiting"][0]["files"]], [b["id"]])
        self.assertEqual(self.c.share(a["id"], "elm", True)["readers"], ["elm"])
        log = self.s._run(lambda db, now: [(r["action"], r["who"]) for r in db.execute("SELECT * FROM file_log WHERE file=1 ORDER BY id")])
        self.assertEqual(log, [("올리기 시작", "user"), ("첨부", "elm"), ("공유", "lark"), ("공유 철회", "lark"), ("공유 철회", "elm"), ("공유", "elm")])

    def test_limits_count_what_is_only_reserved_too(self):
        elm = self.chat["elm"]
        with self.assertRaisesRegex(Refused, "20MB"):
            self.c.reserve(elm, "a", files.ONE + 1)
        for size in (0, -1, True, "3"):
            with self.assertRaises(Refused):
                self.c.reserve(elm, "a", size)
        for n in range(files.PER_MESSAGE):
            self.c.reserve(elm, "a", 1)
        with self.assertRaisesRegex(Refused, "5개"):
            self.c.reserve(elm, "a", 1)
        with mock.patch.object(files, "TOTAL", 10):
            self.c.reserve(self.chat["lark"], "a", 5)
            with self.assertRaisesRegex(Refused, "가득"):
                self.c.reserve(self.chat["lark"], "a", 1)
        with mock.patch.object(files, "SPARE", 1 << 62), self.assertRaisesRegex(Refused, "저장 공간"):
            self.c.reserve(self.chat["lark"], "a", 1)

    def test_many_at_once_cannot_pass_the_total_together(self):
        chats = [self.c.open("elm", f"갈래 {n}")["id"] for n in range(12)]

        def take(chat):
            try:
                return bool(self.c.reserve(chat, "a.bin", 100))
            except Refused:
                return False

        with mock.patch.object(files, "TOTAL", 350), ThreadPoolExecutor(12) as pool:
            self.assertEqual(sum(pool.map(take, chats)), 3)
        self.assertEqual(self.s._run(lambda db, now: db.execute("SELECT SUM(size) FROM files").fetchone()[0]), 300)

    def test_what_was_only_staged_expires_and_what_was_sent_never_goes(self):
        sent = self.put()
        self.c.say(self.chat["elm"], "함께", files=[sent["id"]])
        kept = self.put("b.txt")
        half = self.c.reserve(self.chat["elm"], "c", 10)
        self.c.part_path(half["stored"]).write_bytes(b"123")
        stray = self.c.object_path("ff" * 16)
        stray.parent.mkdir(parents=True, exist_ok=True)
        stray.write_bytes(b"of an older database")
        self.now += files.UPLOADING_FOR
        self.c.tidy()
        self.assertEqual(len(self.on_disk()), 3)  # the unfinished part went
        with self.assertRaises(Refused):
            self.c.stage(half)
        self.now += files.STAGED_FOR
        with self.assertRaisesRegex(Refused, "만료"):
            self.c.say(self.chat["elm"], "늦게", files=[kept["id"]])
        self.assertNotIn("staged", self.c.show(self.chat["elm"]))
        self.now += 10 * 365 * 86400
        self.c.tidy()
        self.assertEqual(len(self.on_disk()), 2)  # the sent one, and what the database does not name
        self.assertTrue(stray.exists())
        self.assertEqual(self.readable("elm", sent["id"])[1], "words")
        with self.assertRaises(Refused):
            self.c.unstage(sent["id"])

    def test_a_changed_original_is_not_handed_on(self):
        a = self.put()
        self.c.say(self.chat["elm"], "함께", files=[a["id"]])
        path = Path(self.c.original(a["id"])["path"])
        path.write_bytes(b"WORDS")
        with self.assertRaisesRegex(Refused, "달라"):
            self.readable("elm", a["id"])
        path.unlink()
        with self.assertRaisesRegex(Refused, "읽지 못했습니다"):
            self.readable("elm", a["id"])

    def test_only_the_owner_of_the_machine_can_read_the_folders(self):
        self.put()
        for path in self.c.files_at.rglob("*"):
            if path.is_dir():
                self.assertEqual(path.stat().st_mode & 0o077, 0, path)


class Registered(Kept):
    """A file is shown to one registration of a name. The same name under another app or token has to be let again."""

    def shared(self, name=NAME):
        a = self.put(name)
        self.c.say(self.chat["elm"], "이 파일을 봐 줘", files=[a["id"]])
        return a

    def sees(self, who, presented):
        """Everything an assistant can ask that could show a file, as one text."""
        chat = self.chat["elm"]
        out = [self.c.attachments(who, "", presented), self.c.attachments(who, chat, presented), self.c.read(chat, me=who, presented=presented),
               self.c.read(chat, presented=presented), self.c.mine(who), self.c.waiting(who)]
        try:
            out.append(self.c.attachment(who, "F-1", 0, presented)[0])
        except Refused as e:
            self.assertEqual(str(e), files.NOT_YOURS)
        return json.dumps(out, ensure_ascii=False)

    def assert_nothing(self, *presented):
        for one in presented:
            seen = self.sees("elm", one)
            self.assertNotIn(NAME, seen, one)
            self.assertNotIn("F-1", seen, one)

    def shown(self):
        return self.c.show(self.chat["elm"])["messages"][0]["files"][0]

    def test_the_same_name_registered_anew_reads_nothing_until_the_user_shares_again(self):
        a, first = self.shared(), self.now_as["elm"]
        self.assertIn(NAME, self.sees("elm", first))
        self.now_as["elm"] = "elm, second"
        self.assert_nothing("elm, second", first, None)  # the new one, a request still carrying the old one, and one that says nothing
        self.assertEqual((self.shown()["readers"], self.shown()["again"]), ([], ["elm"]))
        self.assertEqual(self.c.share(a["id"], "elm", True)["readers"], ["elm"])
        self.assertNotIn("again", self.shown())
        self.assertEqual(self.readable("elm", a["id"])[1], "words")
        self.assert_nothing(first, None)
        rows = self.s._run(lambda db, now: [(r["who"], r["registration"], r["revoked_at"]) for r in db.execute("SELECT * FROM file_grants ORDER BY rowid")])
        self.assertEqual(rows, [("elm", first, None), ("elm", "elm, second", None)])  # what was is kept
        self.c.share(a["id"], "elm", False)  # taking away ends every registration of the name that was ever let
        for self.now_as["elm"] in (first, "elm, second"):
            self.assert_nothing(self.now_as["elm"])
        self.assertNotIn("again", self.shown())
        for value in (first, "elm, second", "lark, first"):
            self.assertNotIn(value, json.dumps([self.c.show(self.chat["elm"]), self.sees("elm", self.now_as["elm"])]))

    def test_nothing_opens_while_the_registration_cannot_be_established(self):
        a = self.shared()
        with self.assertRaisesRegex(Refused, "확인할 수 없어"):
            self.now_as["elm"] = None
            self.c.reserve(self.chat["elm"], "b", 1)
        self.assert_nothing("elm, first", None)
        with self.assertRaisesRegex(Refused, "확인할 수 없어"):
            self.c.share(a["id"], "elm", True)
        self.c.registered = mock.Mock(side_effect=RuntimeError("token file must be mode 0600"))
        self.assert_nothing("elm, first")
        with self.assertRaisesRegex(Refused, "확인할 수 없어"):
            self.c.reserve(self.chat["elm"], "b", 1)
        self.assertEqual(self.shown()["readers"], [])  # the user's screen still works
        silent = Chats(self.s)  # nobody told it how registrations are known
        with self.assertRaisesRegex(Refused, "확인할 수 없어"):
            silent.reserve(self.chat["elm"], "b", 1)
        self.assertEqual(silent.attachments("elm", "", "elm, first")["total"], 0)

    def test_the_screen_looks_each_name_up_once(self):
        for n in range(3):
            self.shared(f"{n}.txt")
        self.c.registered = asked = mock.Mock(side_effect=self.now_as.get)
        self.c.show(self.chat["elm"])
        self.assertEqual(asked.call_args_list, [mock.call("elm")])

    def test_a_file_waiting_to_be_sent_does_not_pass_to_a_new_registration(self):
        a = self.put()
        for self.now_as["elm"] in ("elm, second", None):
            with self.assertRaisesRegex(Refused, "바뀌었습니다"):
                self.c.say(self.chat["elm"], "함께", files=[a["id"]])
            self.assertEqual((self.said(), self.c.show(self.chat["elm"])["staged"][0]["changed"]), ([], True))
        self.c.unstage(a["id"])

    def test_replaced_while_the_bytes_are_coming_in(self):
        held = self.c.reserve(self.chat["elm"], "a", 1)
        self.c.part_path(held["stored"]).write_bytes(b"x")
        self.now_as["elm"] = "elm, second"
        self.assertTrue(self.c.stage(held)["changed"])
        with self.assertRaisesRegex(Refused, "바뀌었습니다"):
            self.c.say(self.chat["elm"], "함께", files=["F-1"])

    def test_taken_back_or_replaced_while_it_is_being_read(self):
        read = files.Files.read_original

        def meanwhile(change):
            def bytes_then_change(chats, stored):
                data = read(chats, stored)
                change()
                return data
            return mock.patch.object(files.Files, "read_original", bytes_then_change)

        a = self.shared()
        for change in (lambda: self.c.share(a["id"], "elm", False), lambda: self.now_as.update(elm="elm, second")):
            self.c.share(a["id"], "elm", True)
            was = self.now_as["elm"]
            with meanwhile(change), self.assertRaisesRegex(Refused, files.NOT_YOURS):
                self.c.attachment("elm", a["id"], 0, was)
        self.c.share(a["id"], "elm", True)
        look, mine = self.c.s._look, self.now_as["elm"]

        def list_then_replace(work):
            out = look(work)
            self.now_as["elm"] = "elm, third"
            return out

        with mock.patch.object(self.c.s, "_look", list_then_replace):
            self.assertEqual(self.c.attachments("elm", "", mine), {"total": 0, "files": []})

    def test_no_read_begun_after_it_was_taken_back_succeeds(self):
        a = self.shared()
        taken, late = threading.Event(), []

        def read(_):
            for _ in range(20):
                after = taken.is_set()
                try:
                    self.readable("elm", a["id"])
                    late.extend([True] if after else [])
                except Refused:
                    pass

        with ThreadPoolExecutor(8) as pool:
            readers = [pool.submit(read, n) for n in range(8)]
            self.c.share(a["id"], "elm", False)
            taken.set()
            for one in readers:
                one.result()
        self.assertEqual(late, [])


class Deleted(Kept):
    """The user deletes a sent file. Nothing reads it from then on, what is left says only that there was one, and no failure says more than was done."""

    SECRET, BODY = "잘못-올린-급여표.txt", "보내면 안 됐던 내용 " * 50

    def sent(self, *names, text="이걸 봐 줘"):
        made = [self.put(name, (self.BODY + name).encode()) for name in names or (self.SECRET,)]
        self.c.say(self.chat["elm"], text, files=[f["id"] for f in made])
        return [f["id"] for f in made]

    def rows(self, sql):
        return self.s._look(lambda db, now: [tuple(r) for r in db.execute(sql)])

    def log(self):
        return [a for (a,) in self.rows("SELECT action FROM file_log WHERE file=1 ORDER BY id")]

    def shown(self):
        out = self.c.show(self.chat["elm"])
        return out, [f for m in out["messages"] for f in m.pop("files", [])]

    def test_what_is_left_says_only_that_there_was_one_and_when(self):
        ident, other = self.sent(self.SECRET, "남길-것.txt")
        self.c.share(ident, "lark", True)
        before, _ = self.shown()
        self.now += 600
        self.assertEqual(self.c.delete(ident), {})
        after, listed = self.shown()
        self.assertEqual((after["messages"], after["tasks"], after["chat"]), (before["messages"], before["tasks"], before["chat"]))
        self.assertEqual(sorted(listed[0]), ["deleted", "id"])
        self.assertEqual((listed[0]["id"], listed[1]["name"]), (ident, "남길-것.txt"))
        self.assertEqual(self.rows("SELECT state,name,mime,size,sha256,registration,deleted_at FROM files WHERE id=1"), [("deleted", "", "", 0, "", "", self.now)])
        self.assertEqual(self.rows("SELECT * FROM file_grants WHERE file=1") + self.rows("SELECT * FROM file_removals"), [])
        self.assertEqual(self.rows("SELECT action,who FROM file_log WHERE file=1 ORDER BY id"),
                         [("올리기 시작", "user"), ("첨부", "elm"), ("공유", "lark"), ("삭제", "user"), ("원본 삭제", "user")])
        self.assertEqual(len(self.on_disk()), 1)
        for who in ("elm", "lark"):
            with self.assertRaisesRegex(Refused, files.NOT_YOURS):
                self.readable(who, ident)
        self.assertEqual(([f["id"] for f in self.listed("elm")["files"]], self.listed("lark")["total"]), ([other], 0))
        for call in (lambda: self.c.original(ident), lambda: self.c.share(ident, "lark", True), lambda: self.c.share(ident, "elm", False),
                     lambda: self.c.unstage(ident), lambda: self.c.say(self.chat["elm"], "다시", files=[ident])):
            with self.assertRaises(Refused):
                call()
        self.assertEqual(self.rows("SELECT state FROM files WHERE id=1"), [("deleted",)])  # taking it back from the tray did not drop the mark

    def test_nothing_of_the_name_or_content_stays_in_the_records(self):
        keep = sqlite3.connect(self.s.path)  # someone else has the records open, so the write-ahead file is not simply thrown away at each close
        self.addCleanup(keep.close)
        keep.execute("SELECT 1 FROM sqlite_master").fetchall()
        others = [self.put(f"{n}-" + "다른것" * 30 + ".txt", b"x" * 20) for n in range(4)]
        ident = self.sent()[0]
        self.c.say(self.chat["elm"], "뒤따르는 말", files=[f["id"] for f in others])
        traces = [self.SECRET.encode(), "급여표".encode(), self.BODY[:30].encode(), hashlib.sha256((self.BODY + self.SECRET).encode()).hexdigest().encode()]
        everything = lambda: b"".join(p.read_bytes() for p in Path(self.s.path).parent.rglob("*") if p.is_file())
        self.assertTrue(all(trace in everything() for trace in traces))
        self.c.delete(ident)
        self.assertEqual([trace for trace in traces if trace in everything()], [])

    def test_asked_again_or_at_once_it_is_deleted_once(self):
        ident = self.sent()[0]
        with ThreadPoolExecutor(8) as pool:
            self.assertEqual(list(pool.map(lambda _: self.c.delete(ident), range(8))), [{}] * 8)
        self.assertEqual(self.c.delete(ident), {})
        self.assertEqual((self.log(), self.on_disk()), (["올리기 시작", "첨부", "삭제", "원본 삭제"], []))

    def test_no_read_begun_after_it_was_deleted_succeeds(self):
        ident = self.sent()[0]
        gone, late, other = threading.Event(), [], []

        def read(_):
            for _ in range(20):
                after = gone.is_set()
                try:
                    self.readable("elm", ident)
                    late.extend([True] if after else [])
                except Refused as e:
                    other.extend([] if str(e) == files.NOT_YOURS else [str(e)])

        with ThreadPoolExecutor(8) as pool:
            readers = [pool.submit(read, n) for n in range(8)]
            self.c.delete(ident)
            gone.set()
            for one in readers:
                one.result()
        self.assertEqual((late, other), ([], []))  # and one caught in the middle says what a share taken back says

    def test_deleted_while_the_web_page_has_the_bytes_in_hand_nothing_is_sent(self):
        held = self.put("그림.png", png())
        self.c.say(self.chat["elm"], "그림", files=[held["id"]])
        web = Web(self.s, Path(self.s.path).parent / "none", chats=self.c)
        web._logged_in = lambda request: True
        client = TestClient(web)
        for suffix, way in (("/preview", "read_original"), ("", "open_original")):
            path, real = f"/files/{held['id']}{suffix}", getattr(files.Files, way)

            def then_deleted(chats, stored, real=real):
                out = real(chats, stored)
                chats.delete(held["id"])
                return out

            self.assertEqual(client.get(path).status_code, 200)
            with mock.patch.object(files.Files, way, then_deleted):
                got = client.get(path)
            self.assertEqual((got.status_code, got.content), (404, "없는 파일입니다.".encode()))
            held = self.put("그림.png", png())  # another for the other way
            self.c.say(self.chat["elm"], "그림", files=[held["id"]])

    def test_a_removal_that_fails_is_not_called_done_and_is_finished_later(self):
        real = files.os.fsync

        def removal(*_, **__):
            raise PermissionError(1, "not allowed")

        def records(*_):
            raise sqlite3.OperationalError("disk is full")

        def folder(fd):
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                raise OSError(5, "cannot make it last")
            real(fd)

        for n, patch in enumerate((mock.patch.object(files.os, "unlink", removal), mock.patch.object(files.Files, "_removed", records),
                                   mock.patch.object(files.os, "fsync", folder))):
            for finish in (self.c.delete, lambda _: self.c.tidy(), lambda _: self.put("다음.txt")):
                with self.subTest(failing=n):
                    ident = self.sent()[0]
                    size = self.rows(f"SELECT size FROM files WHERE id={ident[2:]}")[0][0]
                    with patch:
                        with self.assertRaisesRegex(Refused, "다 마치지 못했습니다"):
                            self.c.delete(ident)
                        with self.assertRaisesRegex(Refused, "다 마치지 못했습니다"):
                            self.c.delete(ident)
                        self.c.tidy()  # and starting up does not fail over it
                        self.assertEqual(self.shown()[1][-1] | {"deleted": ""}, {"id": ident, "deleted": "", "unfinished": True})
                        for call in (lambda: self.readable("elm", ident), lambda: self.c.original(ident)):
                            with self.assertRaises(Refused):
                                call()
                        self.assertEqual(self.rows("SELECT SUM(size) FROM file_removals"), [(size,)])  # its room is still taken
                    finish(ident)
                    self.assertNotIn("unfinished", self.shown()[1][-1])
                    self.assertEqual(self.rows("SELECT * FROM file_removals"), [])
                    for staged in self.c.show(self.chat["elm"]).get("staged", []):
                        self.c.unstage(staged["id"])
                    self.assertEqual(self.on_disk(), [])

    def test_the_process_ending_between_hiding_and_removing_leaves_it_hidden(self):
        ident = self.sent()[0]
        code = ("import os,sys,files\nfrom chat import Chats\nfrom store import Store\n"
                "files.remove_file=lambda *a: os._exit(9)\n"
                "Chats(Store(sys.argv[1], lambda: {'elm','lark'}), lambda who: 'x').delete(sys.argv[2])")
        ended = subprocess.run([sys.executable, "-c", code, self.s.path, ident], cwd=Path(files.__file__).parent, capture_output=True)
        self.assertEqual(ended.returncode, 9, ended.stderr)
        self.assertEqual((len(self.on_disk()), self.shown()[1][0]["unfinished"]), (1, True))
        with self.assertRaises(Refused):
            self.readable("elm", ident)
        again = Chats(self.s, self.c.registered)  # as at the next start
        again.tidy()
        self.assertEqual((self.on_disk(), self.shown()[1][0].get("unfinished"), self.log()[-1]), ([], None, "원본 삭제"))

    def test_a_link_or_anything_else_in_its_place_is_not_followed(self):
        outside = Path(self.s.path).parent / "outside"
        outside.mkdir()
        for case in ("the original", "its folder", "all of files", "a directory"):
            with self.subTest(case):
                ident = self.sent()[0]
                stored = self.rows(f"SELECT stored FROM files WHERE id={ident[2:]}")[0][0]
                real = self.c.object_path(stored)
                spot = {"the original": real, "its folder": real.parent, "all of files": self.c.files_at, "a directory": real}[case]
                aside = outside / f"{case}-aside"
                spot.rename(aside)
                if case == "a directory":
                    spot.mkdir()
                else:
                    spot.symlink_to(aside)
                with self.assertRaisesRegex(Refused, "읽지 못했습니다"):
                    self.readable("elm", ident)  # not read through it either
                with self.assertRaises(OSError):
                    self.c.read_original(stored)
                with self.assertRaisesRegex(Refused, "다 마치지 못했습니다"):
                    self.c.delete(ident)
                self.assertEqual([p.read_bytes() for p in ([aside] if aside.is_file() else aside.rglob(stored))], [(self.BODY + self.SECRET).encode()])
                spot.rmdir() if case == "a directory" else spot.unlink()
                aside.rename(spot)
                self.assertEqual((self.c.delete(ident), self.on_disk()), ({}, []))
        for bad in ("../" * 4 + "etc", "a" * 31, "A" * 32, "a" * 32 + "/x"):
            with self.assertRaises(OSError):
                files.remove_file(self.c.files_at, bad)
            with self.assertRaises(OSError):
                files.open_file(self.c.files_at, bad)

    def test_the_room_is_free_again_and_it_does_not_count_as_waiting(self):
        for _ in range(3):
            for ident in self.sent(*[f"{n}.txt" for n in range(files.PER_MESSAGE)]):
                self.c.delete(ident)
        with mock.patch.object(files, "TOTAL", 1000):
            first = self.put("a", b"x" * 800)
            self.c.say(self.chat["elm"], "함께", files=[first["id"]])
            with self.assertRaisesRegex(Refused, "가득"):
                self.put("b", b"x" * 300)
            self.c.delete(first["id"])
            self.put("b", b"x" * 300)

    def test_whoever_holds_the_conversation_now_the_user_can_delete(self):
        ident = self.sent()[0]
        self.s._run(lambda db, now: db.execute("UPDATE chats SET base=0,archived_at=?", (now,)))
        self.names, self.now_as = {"lark"}, {}
        self.assertEqual((self.c.delete(ident), self.on_disk()), ({}, []))
        self.names, self.now_as = {"elm", "lark"}, {"elm": "elm, second"}  # the name given out again
        self.assertEqual(self.listed("elm"), {"total": 0, "files": []})

    def test_what_was_not_sent_is_taken_from_the_tray_and_a_failure_there_is_said(self):
        waiting = self.put()
        for ref in (waiting["id"], "F-999", "T-1"):
            with self.assertRaises(Refused):
                self.c.delete(ref)
        self.assertEqual(len(self.on_disk()), 1)
        with mock.patch.object(files, "remove_file", side_effect=OSError), self.assertRaisesRegex(Refused, "아직 지우지 못했습니다"):
            self.c.unstage(waiting["id"])
        self.assertEqual(("staged" in self.c.show(self.chat["elm"]), len(self.on_disk())), (False, 1))
        self.c.tidy()
        self.assertEqual(self.on_disk(), [])


# the storage tests above are run once, not again for every class that borrows their setting
for name in [n for n in vars(Kept) if n.startswith("test_")]:
    setattr(Registered, name, None)
    setattr(Deleted, name, None)


class Named(unittest.TestCase):
    def test_nothing_hides_something_else_of_the_same_name(self):
        own = lambda of: {name for name in vars(of) if not name.startswith("__")}
        self.assertEqual((own(Chats) & own(files.Files), own(Chats) & own(Steps), own(files.Files) & own(Steps)), (set(), set(), set()))
        self.assertEqual(own(Web(None, None)) & own(Web), set())


class Taken(unittest.TestCase):
    """What a name and a file's bytes are taken for."""

    def test_names_lose_paths_controls_and_direction_marks(self):
        for given, name in (("../../etc/passwd", "_.._etc_passwd"), ("C:\\a\\b.txt", "C:_a_b.txt"), ("a\r\nb\tc.txt", "a b c.txt"),
                            ("cod\u202egpj.exe", "codgpj.exe"), ("a\0b\u200b.txt", "ab.txt"), ("...", "file"), ("", "file"), (".env", "env")):
            self.assertEqual(files.display_name(given), name, repr(given))
        long = files.display_name("가" * 400 + ".pdf")
        self.assertEqual((len(long), long[-4:]), (files.NAME, ".pdf"))
        self.assertLessEqual(len(files.display_name("a." + "b" * 400)), files.NAME)

    def test_what_is_not_a_picture(self):
        for name, data in (("a.html", b"<script>alert(1)</script>"), ("a.svg", b"<svg xmlns='x' onload='alert(1)'/>"), ("a.txt", "글".encode())):
            self.assertEqual(files.inspect(name, data), ("text", "text/plain"), name)
        self.assertEqual(files.inspect("a.zip", b"PK\3\4\0\0")[0], "file")


class Served(unittest.TestCase):
    """The real process: the web page's session on one side, assistants' tokens on the other."""

    setUpClass = classmethod(test_server.Live.setUpClass.__func__)
    call, ok, browser = test_server.Live.call, test_server.Live.ok, test_server.Live.browser

    def up(self, client, chat, name, data, **headers):
        return client.post("/api/upload/" + chat, content=data, headers={"Origin": self.url, "Content-Type": "application/octet-stream", "X-File-Name": quote(name)} | headers)

    def send(self, client, path, **data):
        return client.post("/api/" + path, json=data, headers={"Origin": self.url})

    def branch(self, who="elm", title="첨부 갈래"):
        return self.ok(who, "open_chat", title=title)["id"]

    def attach(self, client, chat, name, data, text="이 파일을 봐 줘"):
        ident = self.up(client, chat, name, data).json()["id"]
        sent = self.send(client, "say/" + chat, text=text, files=[ident])
        self.assertEqual(sent.status_code, 200, sent.text)
        return ident

    def parts(self):
        return [p for p in (self.data / "files" / "parts").glob("*")]

    def test_nothing_is_open_without_the_session_and_from_this_page(self):
        client, chat = self.browser(), self.branch()
        ident = self.attach(client, chat, "a.png", png())
        for headers in ({}, {"Authorization": f"Bearer {test_server.TEST_TOKENS['elm']}"}, {"Cookie": "__Host-handoff=9999999999.abc"}):
            with self.subTest(headers=headers):
                for path in (f"/files/{ident}", f"/files/{ident}/preview"):
                    for method in ("GET", "HEAD"):
                        got = httpx.request(method, self.url + path, headers=headers)
                        self.assertEqual((got.status_code, got.headers.get("location"), got.content), (303, "/login", b""))
                self.assertEqual(self.up(httpx.Client(base_url=self.url, headers=headers), chat, "a", b"1").status_code, 401)
                for path in (f"unstage/{ident}", f"share/{ident}"):
                    self.assertEqual(self.send(httpx.Client(base_url=self.url, headers=headers), path, who="lark", on=True).status_code, 401)
        self.assertEqual(self.up(client, chat, "a", b"1", Origin="https://elsewhere.example").status_code, 403)
        for kind in ("multipart/form-data; boundary=x", "text/plain", "application/x-www-form-urlencoded", "application/json"):
            self.assertEqual(self.up(client, chat, "a", b"1", **{"Content-Type": kind}).status_code, 403, kind)
        for path in ("/files/F-999", "/files/F-99999999999999999999", "/files/T-1", "/files/..%2F..%2Ftokens", "/files/F-1/preview/x"):
            self.assertIn(client.get(path).status_code, (303, 404), path)
            self.assertNotIn(test_server.TEST_TOKENS["elm"], client.get(path).text)

    def test_an_original_is_saved_and_only_a_safe_picture_is_drawn(self):
        client, chat = self.browser(), self.branch()
        page = b"<html><script>alert(document.cookie)</script>"
        doc, pic = self.attach(client, chat, 'x"; a=b;\r\n가.html', page), self.attach(client, chat, "그림.png", png())
        got = client.get(f"/files/{doc}")
        self.assertEqual((got.content, got.headers["content-type"], got.headers["x-content-type-options"], got.headers["cross-origin-resource-policy"]),
                         (page, "application/octet-stream", "nosniff", "same-origin"))
        self.assertIn("sandbox", got.headers["content-security-policy"])
        self.assertEqual(got.headers["content-disposition"], "attachment; filename=\"x__ a_b_ _.html\"; filename*=UTF-8''x%22%3B%20a%3Db%3B%20%EA%B0%80.html")
        self.assertEqual(client.get(f"/files/{doc}/preview").status_code, 404)
        seen = client.get(f"/files/{pic}/preview")
        self.assertEqual((seen.content, seen.headers["content-type"], seen.headers["content-disposition"][:6], seen.headers["cache-control"]),
                         (png(), "image/png", "inline", "private, no-store"))
        self.assertEqual(client.get(f"/files/{pic}/preview", headers={"If-None-Match": seen.headers["etag"]}).status_code, 304)
        self.assertEqual(httpx.get(self.url + f"/files/{pic}/preview", headers={"If-None-Match": seen.headers["etag"]}).status_code, 303)
        self.assertEqual(client.get(f"/files/{pic}").headers["content-disposition"][:10], "attachment")
        self.assertNotIn("그림", (self.data / "log").read_text())
        self.assertEqual([p.name for p in (self.data / "files").rglob("*") if p.is_file() and len(p.name) != 32], [])  # names of our own only

    def test_what_has_not_changed_is_not_sent_again_and_the_session_is_asked_first(self):
        client, chat = self.browser(), self.branch()
        ident = self.attach(client, chat, NAME, b"words", text="긴 말 " * 500)
        asked = lambda path, **headers: client.get(path, headers=headers)
        for path in ("/api/state", "/api/chats/" + chat):
            with self.subTest(path=path):
                first = asked(path)
                again = asked(path, **{"If-None-Match": first.headers["etag"]})
                self.assertEqual((again.status_code, again.content, again.headers["etag"], again.headers["cache-control"]), (304, b"", first.headers["etag"], "no-store"))
                self.assertRegex(again.headers["x-now"], r"^\d{4}-\d\d-\d\dT")
                for stranger in ({}, {"Cookie": "__Host-handoff=9999999999.abc"}):  # a mark opens nothing
                    got = httpx.get(self.url + path, headers=stranger | {"If-None-Match": first.headers["etag"]})
                    self.assertEqual((got.status_code, "etag" in got.headers), (401, False))
        shown = asked("/api/chats/" + chat)
        self.assertEqual((shown.headers["content-encoding"], shown.headers["vary"]), ("gzip", "Accept-Encoding"))
        self.assertLess(shown.num_bytes_downloaded * 3, len(shown.content))
        self.assertNotIn("content-encoding", asked("/api/chats/" + chat, **{"Accept-Encoding": "identity"}).headers)
        tag = shown.headers["etag"]
        for change, path, data in ((lambda: self.send(client, f"share/{ident}", who="lark", on=True), None, None), (lambda: self.send(client, "delete/" + ident), None, None)):
            self.assertEqual(change().status_code, 200)
            now = asked("/api/chats/" + chat, **{"If-None-Match": tag})
            self.assertEqual(now.status_code, 200)
            tag = now.headers["etag"]
        self.assertNotIn(NAME, now.text)

    def test_the_small_picture_and_the_looking_again(self):
        client, chat = self.browser(), self.branch()
        pic = self.up(client, chat, "그림.png", png(padding=200_000)).json()["id"]
        small = test_images.BASE
        post = lambda body, who=client, ident=pic, **headers: who.post("/api/thumb/" + ident, content=body, headers={"Origin": self.url, "Content-Type": "image/jpeg"} | headers)
        self.assertEqual(client.get(f"/files/{pic}/thumb").status_code, 404)  # none yet
        for code, got in ((401, post(small, httpx.Client(base_url=self.url))), (403, post(small, Origin="https://elsewhere.example")),
                          (403, post(small, **{"Content-Type": "text/plain"})), (413, post(small + b"x" * files.THUMB)), (409, post(png())), (409, post(small, ident="F-999"))):
            self.assertEqual(got.status_code, code, got.text)
        self.assertEqual(post(small).status_code, 200)
        self.assertEqual(self.send(client, "say/" + chat, text="그림", files=[pic]).status_code, 200)
        self.assertEqual(post(small).status_code, 409)  # sent: not changed any more
        got = client.get(f"/files/{pic}/thumb")
        self.assertEqual((got.content, got.headers["content-type"], got.headers["cache-control"]), (images.bare_jpeg(small, files.THUMB_SIDE), "image/jpeg", "private, no-store"))
        head = client.head(f"/files/{pic}/preview")
        self.assertEqual((head.status_code, head.content, head.num_bytes_downloaded), (200, b"", 0))
        tag = client.get(f"/files/{pic}/preview").headers["etag"]
        self.assertNotEqual(tag, got.headers["etag"])
        stranger = httpx.Client(base_url=self.url)
        for path in (f"/files/{pic}/thumb", f"/files/{pic}/preview"):
            for method in ("GET", "HEAD"):
                self.assertEqual(stranger.request(method, path, headers={"If-None-Match": "*"}).status_code, 303)
        with closing(sqlite3.connect(self.data / "handoff.sqlite3")) as db:  # the server is shared by these tests: only this file's own
            stored = db.execute("SELECT stored FROM files WHERE id=?", (int(pic[2:]),)).fetchone()[0]
        self.assertEqual(sorted(p.parts[-3] for p in (self.data / "files").rglob(stored)), ["objects", "thumbs"])
        self.assertEqual(self.send(client, "delete/" + pic).status_code, 200)
        for path, etag in ((f"/files/{pic}/thumb", got.headers["etag"]), (f"/files/{pic}/preview", tag), (f"/files/{pic}", '"old"')):
            for method in ("GET", "HEAD"):
                self.assertEqual(client.request(method, path, headers={"If-None-Match": etag}).status_code, 404, (method, path))
        self.assertEqual(list((self.data / "files").rglob(stored)), [])

    def test_twenty_megabytes_go_through_and_a_byte_more_does_not(self):
        client, chat = self.browser(), self.branch()
        data = bytes(files.ONE)
        got = self.up(client, chat, "big.bin", data)
        self.assertEqual((got.status_code, got.json().get("size")), (200, files.ONE))
        self.assertEqual(client.get(f"/files/{got.json()['id']}").content, data)
        try:
            over = self.up(client, chat, "over.bin", data + b"x")
            self.assertEqual(over.status_code, 409)
        except httpx.TransportError:  # refused before the body was read, and the connection closed on the rest of it
            pass
        self.assertEqual([f["name"] for f in client.get("/api/chats/" + chat).json()["staged"]], ["big.bin"])
        self.assertEqual(self.send(client, "unstage/" + got.json()["id"]).status_code, 200)
        self.assertEqual(client.get(f"/files/{got.json()['id']}").status_code, 404)

    def test_an_upload_cut_off_or_without_its_size_leaves_nothing(self):
        client, chat = self.browser(), self.branch()
        at = urlsplit(self.url)
        head = (f"POST /api/upload/{chat} HTTP/1.1\r\nHost: {at.netloc}\r\nOrigin: {self.url}\r\nCookie: {client.headers['Cookie']}\r\n"
                "Content-Type: application/octet-stream\r\nX-File-Name: cut.bin\r\n")
        with socket.create_connection((at.hostname, at.port)) as s:
            s.sendall((head + "Content-Length: 100000\r\n\r\n").encode() + b"x" * 100)
            for _ in range(100):
                if self.parts():
                    break
                time.sleep(0.05)
            self.assertEqual(len(self.parts()), 1)
        for _ in range(100):
            if not self.parts():
                break
            time.sleep(0.05)
        self.assertEqual((self.parts(), "staged" in client.get("/api/chats/" + chat).json()), ([], False))
        with socket.create_connection((at.hostname, at.port)) as s:
            s.sendall((head + "Transfer-Encoding: chunked\r\n\r\n3\r\nabc\r\n0\r\n\r\n").encode())
            self.assertIn(b"411", s.recv(100))

    def test_two_uploads_at_once_each_arrive_whole(self):
        client, chat = self.browser(), self.branch()
        with ThreadPoolExecutor(8) as pool:
            got = list(pool.map(lambda n: self.up(client, chat, f"{n}.bin", bytes([n]) * 300_000), range(8)))
        self.assertEqual(sorted(r.status_code for r in got), [200] * files.PER_MESSAGE + [409] * 3)
        for n, r in enumerate(got):
            if r.status_code == 200:
                self.assertEqual(client.get(f"/files/{r.json()['id']}").content, bytes([n]) * 300_000)
        self.assertEqual(self.parts(), [])

    def test_an_assistant_reads_through_its_tools_and_another_is_told_nothing(self):
        client, chat = self.browser(), self.branch()
        text = "첫 줄\n" + "가" * files.TEXT_PART + "끝"
        ident = self.attach(client, chat, NAME, ("\ufeff" + text).encode())
        pic = self.attach(client, chat, "p.png", png())
        zipped = self.attach(client, chat, "z.zip", b"PK\3\4\0\0\0")
        large = self.attach(client, chat, "l.png", png(padding=files.AS_PICTURE))
        mine = self.ok("elm", "read_chat", chat=chat)
        self.assertEqual([f["kind"] for m in mine["waiting"] for f in m["files"]], ["text", "picture", "other", "picture"])
        first = self.call("elm", ("read_attachment", {"file": ident}))[0]
        told = json.loads(first.content[0].text)
        self.assertEqual((told["chars"], told["next_offset"], first.content[1].text), (len(text), files.TEXT_PART, text[:files.TEXT_PART]))
        rest = self.call("elm", ("read_attachment", {"file": ident, "offset": told["next_offset"]}))[0]
        self.assertEqual(first.content[1].text + rest.content[1].text, text)
        shown = self.call("elm", ("read_attachment", {"file": pic}))[0].content[1]
        self.assertEqual((shown.type, shown.mimeType), ("image", "image/png"))
        for one in (zipped, large):
            got = self.call("elm", ("read_attachment", {"file": one}))[0]
            self.assertEqual((len(got.content), "unread" in json.loads(got.content[0].text)), (1, True))
        self.assertEqual(self.ok("elm", "list_attachments", chat=chat)["total"], 4)

        self.assertTrue(self.call("lark", ("read_chat", {"chat": chat}))[0].isError)
        other = [self.ok("lark", "read_context", chat=self.branch("lark")), self.ok("lark", "inbox"),
                 self.ok("lark", "list_attachments"), self.ok("lark", "list_attachments", chat=chat), self.ok("lark", "my_chats"), self.ok("lark", "search", query="비밀")]
        for seen in other:
            self.assertNotIn(NAME, json.dumps(seen, ensure_ascii=False))
            self.assertNotIn(ident, json.dumps(seen, ensure_ascii=False))
        refusals = {self.call("lark", ("read_attachment", {"file": f}))[0].content[0].text for f in (ident, pic, "F-999", "nonsense")}
        self.assertEqual(len(refusals), 1)  # none and not yours look the same
        self.assertEqual(self.send(client, "share/" + ident, who="lark", on=True).status_code, 200)
        self.assertEqual(self.ok("lark", "list_attachments")["files"], [{k: v for k, v in f.items() if k in ("id", "name", "size", "kind", "content", "at")}
                                                                        for f in self.ok("lark", "list_attachments")["files"]])  # no number of elm's conversation
        self.assertFalse(self.call("lark", ("read_attachment", {"file": ident}))[0].isError)
        self.assertEqual(self.send(client, "share/" + ident, who="lark", on=False).status_code, 200)
        self.assertTrue(self.call("lark", ("read_attachment", {"file": ident}))[0].isError)
        self.assertEqual(self.send(client, "share/" + ident, who="lark", on="yes").status_code, 400)

    def test_readers_and_separate_draft_tools(self):
        tools = {t.name: t for t in self.call("elm")}
        for name in ("list_attachments", "read_attachment"):
            self.assertEqual((tools[name].annotations.readOnlyHint, tools[name].annotations.destructiveHint), (True, False))
        self.assertEqual(sorted(n for n in tools if "attach" in n or "file" in n or "upload" in n),
                         ["abort_upload", "append_upload", "finish_upload", "list_attachments", "prepare_upload", "read_attachment"])
        self.assertIsNone(tools["read_attachment"].outputSchema)

    def test_only_the_owners_page_deletes_and_nothing_is_read_after(self):
        client, chat = self.browser(), self.branch()
        name, on_disk = "지울-그림.png", lambda: {p for p in (self.data / "files").rglob("*") if p.is_file()}
        before = on_disk()
        ident = self.attach(client, chat, name, png())
        made = on_disk() - before
        self.assertEqual(len(made), 1)
        tag = client.get(f"/files/{ident}/preview").headers["etag"]
        for headers in ({}, {"Authorization": f"Bearer {test_server.TEST_TOKENS['elm']}"}, {"Cookie": "__Host-handoff=9999999999.abc"}):
            with self.subTest(headers=headers):
                self.assertEqual(self.send(httpx.Client(base_url=self.url, headers=headers), "delete/" + ident).status_code, 401)
        self.assertEqual(client.post("/api/delete/" + ident, json={}, headers={"Origin": "https://elsewhere.example"}).status_code, 403)
        self.assertEqual(client.post("/api/delete/" + ident, json={}).status_code, 403)  # no origin at all
        self.assertEqual(client.post("/api/delete/" + ident, content=b"{}", headers={"Origin": self.url, "Content-Type": "text/plain"}).status_code, 403)
        self.assertEqual(client.get("/api/delete/" + ident).status_code, 404)
        self.assertEqual(client.get(f"/files/{ident}").content, png())
        self.assertEqual([n for n in {t.name for t in self.call("elm")} if "delete" in n or "remove" in n or "erase" in n], [])

        got = self.send(client, "delete/" + ident)
        self.assertEqual((got.status_code, got.json()), (200, {}))
        self.assertEqual(self.send(client, "delete/" + ident).status_code, 200)
        for path in (f"/files/{ident}", f"/files/{ident}/preview"):
            for method in ("GET", "HEAD"):
                self.assertEqual(client.request(method, path, headers={"If-None-Match": tag}).status_code, 404)
        mark = [m["files"] for m in client.get("/api/chats/" + chat).json()["messages"]]
        self.assertEqual((sorted(mark[0][0]), name in client.get("/api/chats/" + chat).text), (["deleted", "id"], False))
        self.assertEqual(self.ok("elm", "list_attachments", chat=chat)["total"], 0)
        for tool, args in (("read_chat", {"chat": chat}), ("read_context", {"chat": chat})):
            self.assertNotIn(ident, json.dumps(self.ok("elm", tool, **args), ensure_ascii=False), tool)
        self.assertEqual(self.call("elm", ("read_attachment", {"file": ident}))[0].content[0].text,
                         self.call("elm", ("read_attachment", {"file": "F-999"}))[0].content[0].text)
        self.assertEqual(on_disk(), before)
        self.assertNotIn("지울-그림", (self.data / "log").read_text())
        self.assertEqual((self.send(client, "delete/F-999").status_code, self.send(client, "share/" + ident, who="lark", on=True).status_code), (409, 409))

    def test_text_without_files_is_read_as_before(self):
        client, chat = self.browser(), self.branch()
        self.assertEqual(self.send(client, "say/" + chat, text="파일 없는 말").status_code, 200)
        shown = client.get("/api/chats/" + chat).json()
        self.assertEqual(("files" in shown["messages"][0], "staged" in shown), (False, False))
        read = self.ok("elm", "read_chat", chat=chat)
        self.assertNotIn("files", read["waiting"][0])


if __name__ == "__main__":
    unittest.main()
