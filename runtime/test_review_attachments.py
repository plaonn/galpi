"""Synthetic attachments of the review forms, through their own way in (review_uploads.py).
Other suites are imported as modules and only their setup is borrowed, so that none of their tests run from here."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
import secrets
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock
from urllib.parse import quote, unquote

import httpx

import backup_files
from chat import Chats
import files
import hooks
from journal import EXERCISE
import recovery
import review_uploads
from review_uploads import ReviewUploads
from store import Refused
import test_files
import test_server
import test_ui

png = test_files.png


class ReviewFiles(unittest.TestCase):
    readable, listed, put = test_files.Kept.readable, test_files.Kept.listed, test_files.Kept.put

    def setUp(self):
        test_files.Kept.setUp(self)
        self.r = ReviewUploads(self.c)

    def result(self, title):
        chat = self.chat["elm"]
        self.c.say(chat, title, cards=[])
        message = self.c.read(chat)["waiting"][-1]["id"]
        task = self.c.reply("elm", chat, [message], "네", "taking", title, "끝", datetime.now(timezone.utc) + timedelta(hours=3))["task"]["id"]
        self.s.done("elm", task, 1, "completed", "합성 결과")
        return self.c.task(task)

    def accepted(self, task):
        self.c.act(task["id"], task["turn"], "accept", card=task["review_card"])
        return self.c.task(task["id"])

    def asked(self, task, batch, slot=0, action="return"):
        return [int(task["id"][2:]), task["turn"], action, task["review_card"] if action == "return" else "", batch, slot]

    def review_put(self, task, action="return", data=b"synthetic", batch=None, slot=0, name="synthetic.txt"):
        """Without a batch the file is a submission of its own, as from another tab."""
        batch = batch or secrets.token_hex(16)
        held = self.r.reserve(self.asked(task, batch, slot, action), name, len(data))
        with open(os.open(self.r.part_path(held), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as part:  # as the web page's request does
            part.write(data)
        return self.r.stage(held) | {"batch": batch}

    def submission(self, task, count, action="return", batch=None):
        batch = batch or secrets.token_hex(16)
        return [self.review_put(task, action, data=f"synthetic {n}".encode(), batch=batch, slot=n) for n in range(count)]

    def send(self, task, made, words="합성 고칠 점", action="return", batch=None, turn=None, slots=None):
        return self.r.submit(task["id"], action, turn or task["turn"], words, task["review_card"] if action == "return" else "",
                             batch or made[0]["batch"], [f["slot"] for f in made] if slots is None else slots)

    def drafts(self):
        return {(batch, slot) for batch, (_, held) in self.r._batches().items() for slot, record in held.items() if "size" in record}

    def keys(self, made):
        return {(f["batch"], f["slot"]) for f in made}

    def rows(self):
        return self.s._look(lambda db, now: [tuple(r) for r in db.execute("SELECT id,state,message,chat,name FROM files ORDER BY id")])

    def kept_bytes(self):
        """What is on disk among the conversations' files, and not in the review's own folder."""
        return sorted(p.name for p in self.c.files_at.rglob("*") if p.is_file())

    def said(self, task, words):
        return [m for m in self.c.show(task["chat"])["messages"] if m.get("text") == words]

    def events(self, task):
        return self.s._look(lambda db, now: db.execute("SELECT COUNT(*) FROM events WHERE ref=?", (task["id"],)).fetchone()[0])

    def unsaid(self, task, words="합성 고칠 점"):
        """Nothing of a refused request is kept: no words, no row, no turn, no bytes among the conversations' files."""
        self.assertEqual((self.said(task, words), self.rows(), self.kept_bytes(), self.c.task(task["id"])["turn"]), ([], [], [], task["turn"]))

    # -- the ordinary conversation, and the records, as they were

    def test_drafts_are_apart_from_the_conversation_and_the_records_until_sent(self):
        task, other = self.result("합성 작업 하나"), self.result("합성 작업 둘")
        schema = lambda: self.s._look(lambda db, now: [tuple(r) for r in db.execute("SELECT name,sql FROM sqlite_master ORDER BY name")])
        before, signal = schema(), lambda: self.c.view_signals([int(task["chat"][2:])])
        self.c.show(task["chat"])
        marks = signal()
        made = self.submission(task, 5)
        self.assertEqual(signal(), marks)  # an upload changes nothing a conversation shows
        self.assertNotIn("staged", self.c.show(task["chat"]))
        self.assertEqual((self.rows(), self.kept_bytes(), self.listed("elm", task["chat"])["total"]), ([], [], 0))
        ordinary = [self.put(f"{n}.txt") for n in range(files.PER_MESSAGE)]  # five of the conversation's own still fit
        self.assertEqual([f["id"] for f in self.c.show(task["chat"])["staged"]], [f["id"] for f in ordinary])
        self.review_put(task)  # and the other way around
        for f in ordinary[1:]:
            self.c.unstage(f["id"])
        self.c.tidy()
        with mock.patch.object(backup_files, "DB", "db"):
            backup_files._snapshot(self.c.files_at.parent, self.c.files_at.parent / "copy")
        with closing(sqlite3.connect(self.c.files_at.parent / "copy")) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM files").fetchone()[0], 0)
        self.assertEqual(len(self.drafts()), 6)
        self.send(task, made)
        self.assertNotEqual(signal(), marks)
        self.assertEqual([f["id"] for f in self.c.show(task["chat"])["staged"]], [ordinary[0]["id"]])  # still waiting, still its own
        message = self.said(task, "합성 고칠 점")[0]
        self.assertEqual((message["task"], [f["name"] for f in message["files"]]), (task["id"], ["synthetic.txt"] * 5))
        self.assertEqual((self.c.task(task["id"])["holder"], self.c.task(other["id"])["holder"]), ("elm", "user"))
        ident = message["files"][2]["id"]
        self.assertEqual(self.readable("elm", ident)[1], "synthetic 2")
        with self.assertRaises(Refused):
            self.readable("lark", ident)
        self.assertEqual(schema(), before)  # no table or column of its own: a copy of the records reads as before
        again = Chats(self.s, lambda who: self.now_as.get(who))
        self.assertEqual(again.attachments("elm", task["chat"], self.now_as["elm"])["total"], 5)
        self.c.delete(ident)
        with self.assertRaises(Refused):
            self.readable("elm", ident)
        self.assertEqual(len(self.kept_bytes()), 5)  # four sent and the ordinary one: the deleted bytes are gone, and no draft copy of any

    def test_folders_and_files_are_the_owners_only(self):
        task = self.result("합성 권한")
        self.review_put(task, data=png(), name="a.png")
        batch = next(iter(self.r._batches()))
        self.r.set_thumbnail(batch, 0, test_files.test_images.BASE)
        found = [self.r.root, *self.r.root.rglob("*")]
        self.assertEqual({(p.is_dir(), p.stat().st_mode & 0o777) for p in found}, {(True, 0o700), (False, 0o600)})
        self.r.submit(task["id"], "return", task["turn"], "합성", task["review_card"], batch, [0])
        shown = self.said(task, "합성")[0]["files"][0]
        self.assertEqual((shown["picture"], shown["thumb"]), (True, True))
        self.assertEqual([p.name for p in self.r.root.rglob("*") if p.is_file() and p.suffix != ".json"], [])

    # -- one submission, its own five

    def test_a_submission_left_behind_does_not_block_a_fresh_one(self):
        task = self.result("합성 중단")
        left = []
        for count in (3, 5):
            with self.subTest(count=count):
                left += self.submission(task, count)  # never sent: the page was left
                fresh = self.submission(task, count)
                self.assertTrue(self.keys(left) <= self.drafts())  # the other is not given up for this one
                for f in fresh:
                    self.assertIn((f["batch"], f["slot"]), self.drafts())
                self.r.discard(fresh[0]["batch"])
        self.assertEqual(self.drafts(), self.keys(left))

    def test_one_submission_holds_five_and_its_own_retry_takes_no_more_room(self):
        task = self.result("합성 한도")
        batch = secrets.token_hex(16)
        made = self.submission(task, 5, batch=batch)
        for slot in (5, -1, "0", None, True):
            with self.assertRaises(Refused):
                self.review_put(task, batch=batch, slot=slot)
        again = self.review_put(task, data=b"synthetic anew", batch=batch, slot=2)  # its answer was lost: the same place is filled anew
        self.assertEqual(self.drafts(), self.keys(made))
        for slots in ([], [0, 1], [0, 0, 1, 2, 3], [0, 1, 2, 3, 4, 5], "01234"):
            with self.subTest(slots=slots), self.assertRaises(Refused):
                self.send(task, made, slots=slots)
        self.unsaid(task)
        self.send(task, made)
        sent = self.said(task, "합성 고칠 점")[0]["files"]
        self.assertEqual((len(sent), self.readable("elm", sent[again["slot"]]["id"])[1]), (5, "synthetic anew"))

    def test_asking_again_after_a_lost_answer_saves_once(self):
        task = self.result("합성 응답 유실")
        made = self.submission(task, 2)
        with ThreadPoolExecutor(max_workers=2) as pool:  # the first still on its way when the second comes
            self.assertEqual(list(pool.map(lambda _: self.send(task, made), range(2))), [{}, {}])
        after = self.events(task)
        self.assertEqual(self.send(task, made, slots=[1, 0]), {})
        self.assertEqual((len(self.said(task, "합성 고칠 점")), self.events(task), len(self.rows())), (1, after, 2))
        for other in (dict(words="다른 말"), dict(turn=task["turn"] + 1), dict(slots=[0])):
            with self.subTest(other=other), self.assertRaises(Refused):
                self.send(task, made, **other)
        with self.assertRaises(Refused):  # a sent submission takes no more files
            self.review_put(task, batch=made[0]["batch"], slot=3)
        self.r.discard(made[0]["batch"])  # nor is it taken back
        self.c.delete(self.said(task, "합성 고칠 점")[0]["files"][0]["id"])  # what the owner took away since does not make it unsaid
        self.assertEqual(self.send(task, made), {})
        self.now += files.STAGED_FOR + 1
        self.review_put(self.result("합성 나중"))  # the receipt is forgotten by then
        with self.assertRaises(Refused):  # and the same request is then too late, never saved twice
            self.send(task, made)
        self.assertEqual(len(self.said(task, "합성 고칠 점")), 1)

    def test_concurrent_submissions_have_one_winner(self):
        task = self.result("합성 동시 검수")
        one, two = self.review_put(task), self.review_put(task)

        def send(item):
            try:
                self.send(task, [item], "동시 요청")
                return True
            except Refused:
                return False

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(send, (one, two)))
        self.assertEqual(sorted(outcomes), [False, True])
        self.assertEqual((len(self.rows()), len(self.said(task, "동시 요청"))), (1, 1))
        loser = (one, two)[outcomes.index(False)]
        self.assertEqual(self.drafts(), self.keys([loser]))
        self.r.discard(loser["batch"])
        self.assertEqual(self.drafts(), set())

    def test_reopening_saves_once_and_a_batch_belongs_to_one_review(self):
        first, second = self.result("합성 재요청 하나"), self.result("합성 재요청 둘")
        old = self.submission(first, 1)
        with self.assertRaises(Refused):
            self.review_put(second, batch=old[0]["batch"], slot=1)
        done = self.accepted(first)
        with self.assertRaises(Refused):
            self.review_put(first)  # the review it was on is over
        with self.assertRaises(Refused):
            self.send(done, old, "다시", "reopen")  # uploaded to send the result back, not to reopen
        self.unsaid(done, "다시")
        made = self.submission(done, 2, "reopen")
        self.send(done, made, "다시", "reopen")
        self.assertEqual(self.send(done, made, "다시", "reopen"), {})
        self.assertEqual((len(self.said(done, "다시")), self.c.task(done["id"])["turn"], self.c.task(done["id"])["holder"]), (1, done["turn"] + 1, "elm"))
        inputs = self.s._look(lambda db, now: db.execute("SELECT 1 FROM review_inputs WHERE task=? AND message=?",
                                                         (int(done["id"][2:]), self.said(done, "다시")[0]["id"])).fetchone())
        self.assertIsNotNone(inputs)

    # -- whose, and for which turn

    def test_the_registration_is_that_of_the_upload(self):
        task = self.result("합성 등록")
        made = self.submission(task, 2)
        self.now_as["elm"] = "elm, second"
        with self.assertRaises(Refused) as refused:
            self.send(task, made)
        self.assertIn("바뀌었습니다", str(refused.exception))
        self.unsaid(task)
        self.now_as.pop("elm")
        with self.assertRaises(Refused):
            self.review_put(task)
        self.now_as["elm"] = "elm, first"
        self.send(task, made)
        self.assertEqual(len(self.said(task, "합성 고칠 점")[0]["files"]), 2)

    def test_a_task_moved_since_the_upload_takes_none_of_them(self):
        task = self.result("합성 이동 전")
        made = self.submission(task, 1)
        other = self.c.start("elm", "합성 새 대화", title="합성 자리")["id"]
        current = self.c.task(task["id"])
        self.s._run(lambda db, now: db.execute("UPDATE tasks SET chat=? WHERE id=?", (int(other[2:]), int(current["id"][2:]))))  # no button moves a task under review
        with self.assertRaises(Refused):
            self.send(self.c.task(task["id"]), made)
        self.assertEqual((self.rows(), self.kept_bytes(), self.c.task(task["id"])["holder"]), ([], [], "user"))

    def test_a_request_that_fails_part_way_leaves_nothing_and_can_be_asked_again(self):
        task = self.result("합성 실패")
        made = self.submission(task, 3)
        with mock.patch.object(self.s, "_done", side_effect=Refused("합성 거절")), self.assertRaises(Refused):
            self.send(task, made)
        self.unsaid(task)
        real, calls = review_uploads._place_bytes, []

        def second_fails(source, target):
            calls.append(target)
            if len(calls) == 2:
                raise OSError("synthetic full disk")
            real(source, target)

        with mock.patch.object(review_uploads, "_place_bytes", second_fails), self.assertRaises(OSError):
            self.send(task, made)
        self.unsaid(task)
        self.assertEqual(self.drafts(), self.keys(made))
        self.send(task, made)
        self.assertEqual(len(self.said(task, "합성 고칠 점")[0]["files"]), 3)

    def test_files_on_another_filesystem_are_written_instead_of_linked(self):
        task = self.result("합성 복사")
        made = self.submission(task, 1)
        with mock.patch.object(review_uploads.os, "link", side_effect=OSError(18, "synthetic cross-device")):
            self.send(task, made)
        ident = self.said(task, "합성 고칠 점")[0]["files"][0]["id"]
        self.assertEqual(self.readable("elm", ident)[1], "synthetic 0")

    def test_changed_bytes_are_not_sent(self):
        task = self.result("합성 훼손")
        made = self.submission(task, 1)
        next(p for p in (self.r.root / made[0]["batch"]).iterdir() if p.suffix != ".json").write_bytes(b"synthetic X")
        with self.assertRaises(Refused):
            self.send(task, made)
        self.unsaid(task)

    # -- room and time

    def test_abandoned_submissions_are_bounded_per_review_and_none_is_given_up(self):
        task, other = self.result("합성 누적"), self.result("합성 다른 작업")
        kept = [f for _ in range(5) for f in self.submission(task, 5)]
        self.now += 60
        with self.assertRaises(Refused) as refused:
            self.review_put(task)
        self.assertIn("25개", str(refused.exception))
        self.assertIn("24시간", str(refused.exception))
        self.assertEqual(self.drafts(), self.keys(kept))
        self.review_put(other)  # another review and the conversation are not held up
        self.put("ordinary.txt")
        self.review_put(task, batch=kept[0]["batch"], slot=0)  # one's own retry needs no new room
        self.now += files.STAGED_FOR
        self.assertEqual(len(self.submission(task, 5)), 5)
        self.assertEqual(len(self.drafts()), 5)  # the expired are swept away

    def test_expiry_gives_up_only_drafts(self):
        task = self.result("합성 만료")
        batch = secrets.token_hex(16)
        held = self.r.reserve(self.asked(task, batch), "합성.txt", 1)
        self.now += files.UPLOADING_FOR + 1
        staged = self.review_put(task)
        self.assertEqual(self.drafts(), self.keys([staged]))
        with self.assertRaises(Refused):
            self.r.stage(held)
        self.now += files.STAGED_FOR + 1
        with self.assertRaises(Refused):
            self.send(task, [staged])
        self.unsaid(task)
        held = self.r.reserve(self.asked(task, batch), "합성.txt", 2)
        self.r.part_path(held).write_bytes(b"x")
        with self.assertRaises(Refused):
            self.r.stage(held)  # not all of it
        self.r.release(held)
        self.assertNotIn((batch, 0), self.drafts())

    def test_drafts_count_toward_the_whole_room_and_a_full_room_saves_nothing(self):
        task = self.result("합성 전체 용량")
        with mock.patch.object(files, "TOTAL", 19):
            made = self.submission(task, 1)  # 11 bytes
            with self.assertRaises(Refused):
                self.review_put(task)
            ordinary = self.put("o.txt", b"x" * 15)  # the conversation's own upload knows nothing of drafts
            with self.assertRaises(Refused):
                self.send(task, made)
            self.assertEqual((self.said(task, "합성 고칠 점"), len(self.rows()), len(self.kept_bytes()), self.drafts()), ([], 1, 1, self.keys(made)))
            self.c.unstage(ordinary["id"])
            self.send(task, made)
        self.assertEqual(len(self.said(task, "합성 고칠 점")), 1)
        with mock.patch.object(shutil, "disk_usage", return_value=mock.Mock(free=files.SPARE)), self.assertRaises(Refused):
            self.review_put(self.c.task(self.result("합성 디스크")["id"]))

    def test_a_request_without_a_proper_name_or_target_takes_nothing(self):
        task = self.result("합성 옛 화면")
        good = self.asked(task, "0f" * 16)
        for review in (None, {}, good[:4], good[:4] + [None, 0], good[:4] + ["A" * 32, 0], good[:4] + ["../" + "0" * 29, 0]):
            with self.subTest(review=review), self.assertRaises(Refused) as refused:
                self.r.reserve(review, "synthetic.txt", 1)
            self.assertIn("새로고침", str(refused.exception))
        for at, value in ((0, "1"), (0, 10 ** 30), (0, 999), (1, 99), (2, "accept"), (3, ""), (3, "R-999"), (3, None)):
            with self.subTest(at=at, value=value), self.assertRaises(Refused):
                self.r.reserve(good[:at] + [value] + good[at + 1:], "synthetic.txt", 1)
        for size in (0, -1, files.ONE + 1, "1"):
            with self.subTest(size=size), self.assertRaises(Refused):
                self.r.reserve(good, "synthetic.txt", size)
        with self.assertRaises(Refused):
            self.r.submit(task["id"], "return", task["turn"], "말", task["review_card"], None, [0])
        for batch in (None, "..", "0f" * 15):
            with self.assertRaises(Refused):
                self.r.discard(batch)
        self.assertEqual(self.drafts(), set())


class ReviewUpkeep(unittest.TestCase):
    """What goes without anyone reviewing: the expired, and what a stop or a failure left behind. Only DATA/review-uploads is touched."""
    readable, listed, put = ReviewFiles.readable, ReviewFiles.listed, ReviewFiles.put
    result, asked, review_put, submission, send, drafts, keys, rows, kept_bytes, said = (
        ReviewFiles.result, ReviewFiles.asked, ReviewFiles.review_put, ReviewFiles.submission, ReviewFiles.send, ReviewFiles.drafts,
        ReviewFiles.keys, ReviewFiles.rows, ReviewFiles.kept_bytes, ReviewFiles.said)
    setUp = ReviewFiles.setUp

    def on_drafts(self):
        return sorted(str(p.relative_to(self.r.root)) for p in self.r.root.rglob("*"))

    def content(self):
        """Names of the files that are not records of a draft."""
        return [p.name for p in self.r.root.rglob("*") if p.is_file() and p.suffix != ".json"]

    def restarted(self):
        """As the server would find them after it stopped: nothing kept in memory."""
        self.c = Chats(self.s, lambda who: self.now_as.get(who))
        self.r = ReviewUploads(self.c)
        return self.r

    def test_expired_drafts_go_without_any_review_activity(self):
        task = self.result("합성 만료 정리")
        held = self.r.reserve(self.asked(task, "0a" * 16), "올리는 중.txt", 4)
        self.r.part_path(held).write_bytes(b"ha")  # cut off here
        picture = self.review_put(task, data=png(), name="a.png", batch="0b" * 16)
        self.r.set_thumbnail(picture["batch"], 0, test_files.test_images.BASE)
        before = self.on_drafts()
        self.r.sweep()
        self.assertEqual(self.on_drafts(), before)  # nothing is due yet
        self.now += files.UPLOADING_FOR
        self.r.sweep()
        self.assertEqual(self.drafts(), self.keys([picture]))
        stored = json.loads((self.r.root / picture["batch"] / "0.json").read_text())["stored"]
        self.assertEqual(sorted(self.content()), [stored, stored + ".thumb"])
        self.now += files.STAGED_FOR
        self.restarted().sweep()
        self.assertEqual(self.on_drafts(), [])

    def test_stopped_or_failed_right_after_saving_is_closed_at_the_next_upkeep(self):
        class Stopped(BaseException):
            pass

        for how in (OSError("synthetic full disk"), Stopped()):
            with self.subTest(how=type(how).__name__):
                task = self.result(f"합성 저장 직후 {type(how).__name__}")
                made, words = self.submission(task, 3), f"합성 {type(how).__name__} 뒤"
                with mock.patch.object(ReviewUploads, "_close", side_effect=how):
                    if isinstance(how, OSError):
                        self.assertEqual(self.send(task, made, words), {})  # saved, and said so
                    else:
                        with self.assertRaises(Stopped):
                            self.send(task, made, words)
                self.assertEqual((len(self.content()), len(self.said(task, words))), (3, 1))  # the copies are left
                bytes_kept = self.kept_bytes()
                self.restarted().sweep()  # long before they expire
                self.assertEqual((self.content(), self.drafts(), self.kept_bytes()), ([], set(), bytes_kept))
                self.assertEqual(self.send(task, made, words), {})  # asked again: the receipt still answers
                self.assertEqual(len(self.said(task, words)), 1)
                ident = self.said(task, words)[0]["files"][2]["id"]
                self.assertEqual(self.readable("elm", ident)[1], "synthetic 2")
        self.now += files.STAGED_FOR
        self.r.sweep()
        self.assertEqual(self.on_drafts(), [])

    def test_saved_drafts_found_after_a_long_stop_still_answer_once(self):
        task = self.result("합성 긴 중단")
        made = self.submission(task, 1)
        with mock.patch.object(ReviewUploads, "_close", side_effect=OSError("synthetic")):
            self.send(task, made)
        self.now += 10 * files.STAGED_FOR
        self.restarted().sweep()
        self.assertEqual(self.content(), [])
        self.assertEqual(self.send(task, made), {})
        self.assertEqual(len(self.said(task, "합성 고칠 점")), 1)

    def test_what_no_record_names_goes_and_live_drafts_and_everything_else_stay(self):
        earlier = self.result("합성 먼저 저장")
        self.send(earlier, [self.review_put(earlier, data=b"saved before")], "합성 먼저")  # a saved original, which has to stay
        task = self.result("합성 찌꺼기")
        live = self.review_put(task, data=png(), name="a.png", batch="0a" * 16)
        self.r.set_thumbnail(live["batch"], 0, test_files.test_images.BASE)
        coming = self.r.reserve(self.asked(task, live["batch"], 1), "오는 중.txt", 4)
        self.r.part_path(coming).write_bytes(b"ha")
        good = self.on_drafts()
        target = next(p for p in self.c.files_at.rglob("*") if p.is_file())
        folder = self.r.root / live["batch"]
        for name in ("0.json.0000.tmp", "scope.json.0000.tmp", "f" * 32, "f" * 32 + ".part", "f" * 32 + ".thumb", "e" * 32 + ".0000.tmp"):
            (folder / name).write_bytes(b"synthetic leftover")
        (folder / "4.json").write_text("{not whole")
        (folder / ("d" * 32)).symlink_to(target)
        for name, left in (("0c" * 16, None), ("0d" * 16, "{")):  # stopped before the first record, or while writing it
            (self.r.root / name).mkdir()
            (self.r.root / name / "scope.json").write_text("{}")
            if left:
                (self.r.root / name / "0.json").write_text(left)
        outside = self.r.root.parent / "synthetic-outside"
        outside.mkdir()
        (outside / "kept.txt").write_text("kept")
        (self.r.root / ("0e" * 16)).symlink_to(outside)  # a link is not a batch of ours
        (self.r.root / "not-a-batch").mkdir()
        (self.r.root / "not-a-batch" / "kept.txt").write_text("kept")
        others = lambda: (self.rows(), self.kept_bytes(), target.read_bytes(), (outside / "kept.txt").read_text())
        before = others()
        self.restarted().sweep()
        self.assertEqual(self.on_drafts(), sorted(good + ["0e" * 16, "not-a-batch", "not-a-batch/kept.txt"]))
        self.assertEqual(others(), before)

    def test_a_record_that_cannot_be_read_leaves_its_batch_alone(self):
        task = self.result("합성 읽기 실패")
        self.review_put(task, batch="0a" * 16)
        (self.r.root / ("0a" * 16) / "1.json").mkdir()  # reading it fails, and not because it is not there
        (self.r.root / ("0a" * 16) / ("f" * 32)).write_bytes(b"x")
        before = self.on_drafts()
        self.now += 10 * files.STAGED_FOR
        self.r.sweep()
        self.assertEqual(self.on_drafts(), before)

    def test_what_cannot_be_removed_stays_counted_is_not_sent_and_goes_later(self):
        task = self.result("합성 삭제 실패")
        made = self.submission(task, 2)
        stuck = json.loads((self.r.root / made[0]["batch"] / "0.json").read_text())["stored"]
        real = review_uploads._remove

        def remove(folder, stored):
            if stored == stuck:
                raise OSError("synthetic busy")
            real(folder, stored)

        self.now += files.STAGED_FOR
        with mock.patch.object(review_uploads, "_remove", remove):
            self.r.sweep()
            self.assertEqual((self.drafts(), self.content()), (self.keys(made[:1]), [stuck]))
            with mock.patch.object(files, "TOTAL", 12), self.assertRaises(Refused):  # its 11 bytes still count
                self.review_put(self.result("합성 용량"), data=b"xx")
            with self.assertRaises(Refused):
                self.send(task, made[:1])
        self.assertEqual((self.rows(), self.said(task, "합성 고칠 점")), ([], []))
        self.r.sweep()
        self.assertEqual(self.on_drafts(), [])

    def test_upkeep_opens_nothing_without_drafts_and_never_raises(self):
        with mock.patch.object(self.s, "_run", side_effect=AssertionError("opened")) as opened:
            self.r.sweep()
        opened.assert_not_called()
        self.review_put(self.result("합성 오류"))
        with mock.patch.object(self.s, "_run", side_effect=sqlite3.OperationalError("database is locked")):
            self.r.sweep()

    def test_the_servers_own_loop_runs_it_and_not_while_records_are_held_back(self):
        task = self.result("합성 주기")
        self.review_put(task)
        self.now += files.STAGED_FOR
        loop = hooks.Hooks(self.s, "https://h.example", lambda *a: 200)
        loop.upkeep = self.r.sweep
        with mock.patch.object(hooks, "TICK", 0.02):
            held = threading.Event()
            with mock.patch.object(loop, "_quarantined", side_effect=lambda: held.set() or True):
                loop.start()
                self.assertTrue(held.wait(5))
                time.sleep(0.1)
                self.assertEqual(len(self.drafts()), 1)
            deadline = time.monotonic() + 5
            while self.on_drafts() and time.monotonic() < deadline:
                time.sleep(0.02)
            loop.stop()
        self.assertEqual(self.on_drafts(), [])


# One submission in a process of its own, which ends on the spot at the named point: no handler, no finally, no rollback of ours.
DIES = """
import json, os, sys
from pathlib import Path
from chat import Chats
from store import Store
import review_uploads
where, path, now, names, now_as, request = json.loads(sys.argv[1])
s = Store(Path(path), lambda: set(names), lambda: now)
c = Chats(s, lambda who: now_as.get(who))
r = review_uploads.ReviewUploads(c)
stop = lambda *a, **k: os._exit(9)
real, placed = review_uploads._place_bytes, []
def place(source, target):
    if where == "cut_copy":  # stands for the copy made across filesystems, cut off
        with open(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as to:
            to.write(source.read_bytes()[:3])
        os._exit(9)
    real(source, target)
    placed.append(target)
    if len(placed) == {"first_placed": 1, "picture_placed": 2}.get(where):
        os._exit(9)
review_uploads._place_bytes = place
if where == "rows_written": c._attach = stop
if where == "before_commit": s._done = stop
if where == "after_commit": r._close = stop
r.submit(*request)
"""
BEFORE_COMMIT = ("first_placed", "picture_placed", "cut_copy", "rows_written", "before_commit")
MONTH = 30 * 24 * 3600


class ReviewLeftovers(unittest.TestCase):
    """A submission that placed files under DATA/files and was never saved: what is taken back, and what must stay. Only review uploads are used."""
    result, asked, review_put, send, drafts, rows, said, readable = (ReviewFiles.result, ReviewFiles.asked, ReviewFiles.review_put, ReviewFiles.send,
                                                                     ReviewFiles.drafts, ReviewFiles.rows, ReviewFiles.said, ReviewFiles.readable)
    setUp, on_drafts, restarted = ReviewFiles.setUp, ReviewUpkeep.on_drafts, ReviewUpkeep.restarted

    def chosen(self, title):
        """A result with a picture, its small one, and a text file waiting to be sent back with it."""
        task = self.result(title)
        batch = secrets.token_hex(16)
        made = [self.review_put(task, data=png(), name="a.png", batch=batch), self.review_put(task, batch=batch, slot=1)]
        self.r.set_thumbnail(batch, 0, test_files.test_images.BASE)
        return task, made

    def die(self, where, task, made, words="합성 고칠 점"):
        request = [task["id"], "return", task["turn"], words, task["review_card"], made[0]["batch"], [f["slot"] for f in made]]
        got = subprocess.run([sys.executable, "-c", DIES, json.dumps([where, str(self.s.path), self.now, sorted(self.names), self.now_as, request])],
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(got.returncode, 9, got.stderr)
        self.restarted()

    def names_of(self, made):
        records = [json.loads((self.r.root / f["batch"] / f"{f['slot']}.json").read_text()) for f in made]
        return [r["stored"] for r in records]

    def shared(self, names):
        """Which of these names lie under DATA/files, and as what."""
        return sorted((p.parent.parent.name, p.name) for p in self.c.files_at.rglob("*") if p.name in names)

    def batch_left(self, made):
        return (self.r.root / made[0]["batch"]).exists()

    def test_a_stop_anywhere_before_the_commit_leaves_nothing_once_expired(self):
        for where in BEFORE_COMMIT:
            with self.subTest(where=where):
                task, made = self.chosen(f"합성 {where}")
                names = self.names_of(made)
                self.die(where, task, made)
                self.assertTrue(self.shared(names))  # left behind, and no row names it
                self.assertEqual(self.rows(), [])
                self.now += MONTH
                self.r.sweep()
                self.assertEqual((self.shared(names), self.batch_left(made)), ([], False))

    def test_leftovers_go_before_expiry_and_the_same_request_then_saves_once(self):
        for where in BEFORE_COMMIT:
            with self.subTest(where=where):
                words = f"합성 {where} 뒤"
                task, made = self.chosen(words + " 작업")
                names = self.names_of(made)
                self.die(where, task, made, words)
                waiting = self.drafts()
                self.r.sweep()
                self.assertEqual((self.shared(names), self.drafts()), ([], waiting))  # the drafts wait on, to be asked again
                self.assertEqual((self.send(task, made, words), self.send(task, made, words)), ({}, {}))
                self.assertEqual(len(self.said(task, words)), 1)
                kept = self.shared(names)
                self.assertEqual([kind for kind, _ in kept], ["objects", "objects", "thumbs"])
                self.now += MONTH
                self.restarted().sweep()
                self.assertEqual((self.shared(names), self.batch_left(made)), (kept, False))  # what was saved stays
                ident = self.said(task, words)[0]["files"][1]["id"]
                self.assertEqual(self.readable("elm", ident)[1], "synthetic")

    def test_asking_again_before_any_upkeep_saves_once(self):
        for where in BEFORE_COMMIT:
            with self.subTest(where=where):
                words = f"합성 {where} 바로"
                task, made = self.chosen(words + " 작업")
                names = self.names_of(made)
                self.die(where, task, made, words)
                self.assertEqual((self.send(task, made, words), self.send(task, made, words)), ({}, {}))
                self.assertEqual((len(self.said(task, words)), len(self.shared(names))), (1, 3))

    def test_saved_before_the_stop_keeps_its_originals_with_the_journal_behind(self):
        task, made = self.chosen("합성 저장 뒤")
        names = self.names_of(made)
        self.die("after_commit", task, made)
        self.assertTrue(self.s._look(lambda db, now: db.execute("SELECT 1 FROM file_events").fetchone()))  # not in the journal yet
        kept = self.shared(names)
        self.r.sweep()
        self.assertEqual((self.shared(names), len(kept), self.drafts()), (kept, 3, set()))
        self.assertEqual(self.send(task, made), {})
        self.assertEqual(len(self.said(task, "합성 고칠 점")), 1)

    def test_a_name_any_record_or_the_journal_holds_stays(self):
        for held_by in ("file_removals", "file_events", "journal"):
            with self.subTest(held_by=held_by):
                task, made = self.chosen(f"합성 참조 {held_by}")
                names = self.names_of(made)
                if held_by == "journal":
                    self.die("after_commit", task, made)
                    self.assertTrue(self.c.sync())
                    drop = ",".join("?" * len(names))
                    self.s._run(lambda db, now: (  # synthetic: records from before the commit put in place by hand, the journal left as it was
                        db.execute(f"DELETE FROM file_grants WHERE file IN (SELECT id FROM files WHERE stored IN ({drop}))", names),
                        db.execute(f"DELETE FROM files WHERE stored IN ({drop})", names)))
                else:
                    self.die("rows_written", task, made)
                    for n, name in enumerate(names):
                        if held_by == "file_removals":
                            self.s._run(lambda db, now: db.execute("INSERT INTO file_removals(stored,file,size) VALUES(?,?,1)", (name, 900 + n)))
                        else:
                            self.s._run(lambda db, now: db.execute("INSERT INTO file_events(uid,at,kind,stored,who,registration) VALUES(?,?,'grant',?,'elm','x')",
                                                                   (secrets.token_hex(16), now, name)))
                kept = self.shared(names)
                self.assertTrue(kept)
                self.now += MONTH
                with mock.patch.object(Chats, "_ready", lambda c: bool(c.trusted)):  # the synthetic rows are not to be carried to the journal first
                    self.c.trusted = True
                    self.r.sweep()
                self.assertEqual((self.shared(names), self.batch_left(made)), (kept, False))

    def test_records_put_back_keep_what_was_placed_before(self):
        task, made = self.chosen("합성 복원")
        names = self.names_of(made)
        self.die("rows_written", task, made)
        kept = self.shared(names)
        recovery.prepare_restore(self.s.path, now=self.now, real_recovery=True)
        self.restarted()
        self.now += MONTH
        self.r.sweep()  # awaiting the owner's confirmation: nothing is judged, and the draft is kept
        self.assertEqual((self.shared(names), self.batch_left(made)), (kept, True))
        recovery.confirm_restore(self.s.path, now=self.now)
        self.restarted().sweep()
        self.assertEqual((self.shared(names), self.batch_left(made)), (kept, False))

    def test_while_the_journal_cannot_be_trusted_nothing_is_taken_back(self):
        first, sent = self.chosen("합성 이력")
        self.send(first, sent, "합성 먼저")
        for trouble in ("gone", "readable_but_not_these_records"):
            with self.subTest(trouble=trouble):
                task, made = self.chosen(f"합성 저널 {trouble}")
                names = self.names_of(made)
                self.die("rows_written", task, made)
                kept = self.shared(names)
                journal = self.c.journal.folder
                aside, mark = journal.with_name("synthetic-aside"), journal / EXERCISE
                if trouble == "gone":
                    journal.rename(aside)
                else:
                    mark.write_text("synthetic")  # a journal of a restore exercise, which these records are not
                self.now += MONTH
                self.restarted().sweep()
                self.r.discard(made[0]["batch"])
                self.assertEqual((self.shared(names), self.batch_left(made)), (kept, True))
                if trouble == "gone":
                    aside.rename(journal)
                else:
                    mark.unlink()
                self.restarted().sweep()
                self.assertEqual((self.shared(names), self.batch_left(made)), ([], False))
                self.now -= MONTH

    def test_what_is_not_provably_the_drafts_own_stays(self):
        first, sent = self.chosen("합성 남의 원본")
        self.send(first, sent, "합성 먼저")
        other = next(p for p in (self.c.files_at / "objects").rglob("*") if p.is_file())
        original = other.read_bytes()
        for case in ("other_bytes", "link_to_another", "a_folder", "draft_bytes_gone", "never_said_placed"):
            with self.subTest(case=case):
                task, made = self.chosen(f"합성 {case}")
                name = self.names_of(made)[0]
                self.die("first_placed", task, made)
                target, folder = self.c.object_path(name), self.r.root / made[0]["batch"]
                if case == "other_bytes":
                    target.unlink()
                    target.write_bytes(b"synthetic, not the draft's")
                elif case == "link_to_another":
                    target.unlink()
                    target.symlink_to(other)
                elif case == "a_folder":
                    target.unlink()
                    target.mkdir()
                elif case == "draft_bytes_gone":
                    (folder / name).unlink()
                else:
                    record = json.loads((folder / "0.json").read_text())
                    del record["placed"]
                    (folder / "0.json").write_text(json.dumps(record))
                before = (target.is_symlink(), target.is_dir(), None if target.is_dir() else target.read_bytes())
                with self.assertRaises(Refused):  # nor is it overwritten by asking again
                    self.send(task, made, f"합성 {case} 다시")
                self.now += MONTH
                self.r.sweep()
                self.assertEqual((target.is_symlink(), target.is_dir(), None if target.is_dir() else target.read_bytes()), before)
                self.assertEqual((other.read_bytes(), self.batch_left(made)), (original, False))
                self.now -= MONTH

    def test_one_batch_is_taken_back_and_the_others_are_untouched(self):
        saved_task, saved = self.chosen("합성 저장된 것")
        saved_names = self.names_of(saved)
        self.send(saved_task, saved, "합성 먼저")
        waiting_task, waiting = self.chosen("합성 기다리는 것")
        task, made = self.chosen("합성 죽은 것")
        names = self.names_of(made)
        self.die("before_commit", task, made)
        others = (self.shared(saved_names), sorted((p.name, p.read_bytes()) for p in (self.r.root / waiting[0]["batch"]).iterdir()), self.rows())
        self.r.sweep()
        self.assertEqual(self.shared(names), [])
        self.assertEqual((self.shared(saved_names), sorted((p.name, p.read_bytes()) for p in (self.r.root / waiting[0]["batch"]).iterdir()), self.rows()), others)
        self.send(waiting_task, waiting, "합성 나중")
        self.assertEqual(len(self.said(waiting_task, "합성 나중")), 1)

    def test_giving_up_or_replacing_a_draft_takes_its_leftovers_with_it(self):
        for act in ("discard", "upload_again", "small_picture_again"):
            with self.subTest(act=act):
                task, made = self.chosen(f"합성 {act}")
                name, batch = self.names_of(made)[0], made[0]["batch"]
                self.die("rows_written", task, made)
                self.assertEqual(len(self.shared([name])), 2)
                if act == "discard":
                    self.r.discard(batch)
                    self.assertFalse(self.batch_left(made))
                elif act == "upload_again":
                    self.review_put(task, data=png(), name="a.png", batch=batch)
                else:
                    self.r.set_thumbnail(batch, 0, test_files.test_images.BASE)
                self.assertEqual(self.shared([name]), [])

    def test_a_failed_request_tidying_late_leaves_what_a_retry_saved(self):
        task, made = self.chosen("합성 늦은 정리")
        names = self.names_of(made)
        records = []
        real = ReviewUploads._take_back
        with mock.patch.object(ReviewUploads, "_take_back", lambda r, folder, placed: records.append((folder, list(placed)))), \
                mock.patch.object(self.s, "_done", side_effect=Refused("합성 거절")), self.assertRaises(Refused):
            self.send(task, made)
        self.send(task, made)  # the retry is saved before the failed request gets to tidying
        kept = self.shared(names)
        real(self.r, *records[0])
        self.assertEqual((self.shared(names), len(kept)), (kept, 3))


class ReviewServed(unittest.TestCase):
    """The real process: the owner's session puts the files in, and the assistant reads them with its token."""

    setUpClass = classmethod(test_server.Live.setUpClass.__func__)
    call, ok, browser = test_server.Live.call, test_server.Live.ok, test_server.Live.browser

    def send(self, client, path, **data):
        return client.post("/api/" + path, json=data, headers={"Origin": self.url})

    def up(self, client, review, data=b"synthetic review", name="합성.txt", **headers):
        return client.post("/api/review-upload", content=data, headers={"Origin": self.url, "Content-Type": "application/octet-stream",
                           "X-File-Name": quote(name), "X-Review-Draft": quote(json.dumps(review))} | headers)

    def test_the_running_server_tidies_the_drafts(self):
        root = self.data / "review-uploads" / ("0f" * 16)
        root.parent.mkdir(mode=0o700, exist_ok=True)
        root.mkdir(mode=0o700)
        (root / "scope.json").write_text("{}")
        (root / "0.json").write_text(json.dumps({"stored": "a" * 32, "size": 1, "state": "staged", "expires": 1}))
        (root / ("a" * 32)).write_bytes(b"x")
        client = self.browser()
        self.assertEqual(self.send(client, "say/H-1", text="합성 말").status_code, 200)  # a write also wakes the loop before its minute
        deadline = time.monotonic() + 10
        while root.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertFalse(root.exists())

    def test_upload_send_and_read(self):
        client = self.browser()
        chat = self.ok("elm", "open_chat", title="합성 검수 갈래")["id"]
        self.assertEqual(self.send(client, "say/" + chat, text="합성 일을 해 줘").status_code, 200)
        asked = self.ok("elm", "read_chat", chat=chat)["waiting"][-1]["id"]
        task = self.ok("elm", "reply", chat=chat, messages=[asked], text="맡을게요.", result="taking", title="합성 일", done_when="끝냄",
                       next_check="2099-01-01T09:00:00+09:00")["task"]["id"]
        self.ok("elm", "done", task=task, turn=1, outcome="completed", summary="합성 결과")
        t = client.get("/api/tasks/" + task).json()
        batch = secrets.token_hex(16)
        review = [int(task[2:]), t["turn"], "return", t["review_card"], batch, 0]
        outside = httpx.Client(base_url=self.url)
        self.addCleanup(outside.close)
        for code, got in ((401, self.up(outside, review)), (403, self.up(client, review, Origin="https://elsewhere.example")),
                          (403, self.up(client, review, **{"Content-Type": "text/plain"})), (400, self.up(client, review, **{"X-Review-Draft": "no"})),
                          (409, self.up(client, review[:4])), (409, self.up(client, review, name="a.png"))):
            self.assertEqual(got.status_code, code, got.text)
        self.assertEqual(self.up(client, review).status_code, 200)
        picture = review[:5] + [1]
        self.assertTrue(self.up(client, picture, data=png(), name="a.png").json()["picture"])
        thumb = lambda who, **headers: who.post(f"/api/review-thumb/{batch}/1", content=test_files.test_images.BASE,
                                                headers={"Origin": self.url, "Content-Type": "image/jpeg"} | headers)
        for code, got in ((401, thumb(outside)), (403, thumb(client, Origin="https://elsewhere.example")), (200, thumb(client))):
            self.assertEqual(got.status_code, code, got.text)
        self.assertNotIn("staged", client.get("/api/chats/" + chat).json())
        body = dict(action="return", turn=t["turn"], text="합성 고칠 점", card=t["review_card"], batch=batch, files=[0, 1])
        self.assertEqual(self.send(outside, "review-submit/" + task, **body).status_code, 401)
        self.assertEqual(client.post("/api/review-submit/" + task, json=body, headers={"Origin": "https://elsewhere.example"}).status_code, 403)
        for again in range(2):
            got = self.send(client, "review-submit/" + task, **body)
            self.assertEqual((got.status_code, got.json()), (200, {}), got.text)
        shown = client.get("/api/chats/" + chat).json()
        message = [m for m in shown["messages"] if m.get("text") == "합성 고칠 점"]
        self.assertEqual((len(message), [f["name"] for f in message[0]["files"]]), (1, ["합성.txt", "a.png"]))
        text, image = (f["id"] for f in message[0]["files"])
        self.assertIn("synthetic review", "".join(c.text for c in self.call("elm", ("read_attachment", {"file": text}))[0].content if c.type == "text"))
        self.assertTrue(self.call("lark", ("read_attachment", {"file": text}))[0].isError)
        self.assertEqual(client.get(f"/files/{image}/thumb").status_code, 200)
        self.assertEqual(self.send(client, "review-discard/" + batch).status_code, 200)
        self.assertEqual(client.get(f"/files/{text}").content, b"synthetic review")  # what was sent stays


@unittest.skipUnless(test_ui.sync_playwright, "playwright is not installed")
class ReviewScreen(test_ui.Page):
    """What one press of the button is on the server: its own five, asked again under the same name only while nothing changed."""

    names = {"elm", "lark"}
    engines, at, fits = test_ui.AskedAgain.engines, test_ui.AskedAgain.at, test_ui.AskedAgain.fits

    def setUp(self):
        super().setUp()
        self.c.registered = lambda who: f"the registration of {who}"

    def open(self, page):
        page.get_by_role("button", name="고쳐 달라고 하기", exact=True).first.click()
        return page.locator("form.reply").filter(has=page.get_by_role("button", name="파일 첨부"))

    def attach(self, page, form, *chosen):
        with page.expect_file_chooser() as chooser:
            form.get_by_role("button", name="파일 첨부").click()
        chooser.value.set_files([{"name": name, "mimeType": "image/png" if name.endswith(".png") else "text/plain", "buffer": data} for name, data in chosen])

    def choose(self, page, form, count, mark="합성"):
        self.attach(page, form, *[(f"{mark}-{i}.txt", b"synthetic") for i in range(count)])
        form.get_by_text(f"{mark}-{count - 1}.txt").wait_for()

    def press(self, form):
        form.get_by_role("button", name="고쳐 달라고 하기", exact=True).click()

    def pump(self, page, want, get):
        """Waits, letting the page's requests reach their handlers meanwhile."""
        for _ in range(100):
            if get() == want:
                break
            page.wait_for_timeout(50)
        self.assertEqual(get(), want)

    def drafts(self):
        return [(batch, slot, r["name"]) for batch, (_, held) in sorted(ReviewUploads(self.c)._batches().items())
                for slot, r in sorted(held.items()) if "size" in r]

    def words(self, text):
        return [m for m in self.c.show("H-1")["messages"] if m.get("text") == text]

    def watch(self, page):
        """(uploads as their review header, bodies of the button's requests) in the order the page sent them."""
        uploads, acts = [], []

        def seen(request):
            if request.url.endswith("/api/review-upload"):
                uploads.append(json.loads(unquote(request.headers["x-review-draft"])))
            elif "/api/review-submit/" in request.url:
                acts.append(request.post_data_json)

        page.on("request", seen)
        return uploads, acts

    @staticmethod
    def slot(route):
        return json.loads(unquote(route.request.headers["x-review-draft"]))[5]

    def test_attachment_on_a_phone_and_a_desk(self):
        for engine, browser in self.engines():
            for width in (390, 1200):
                with self.subTest(engine=engine, width=width):
                    task = self.result(f"합성 검수 {engine} {width}", "합성 결과")
                    errors = []
                    page = self.at(browser, width, f"#task/{task}", errors)
                    form = self.open(page)
                    form.locator("textarea").fill(f"사진처럼 고쳐 주세요 {engine} {width}")
                    self.attach(page, form, ("synthetic.png", png()))
                    form.get_by_text("synthetic.png").wait_for()
                    self.pump(page, 2, lambda: form.locator("img").evaluate("e => e.naturalWidth"))
                    self.fits(page)
                    self.press(form)
                    page.locator("#toast", has_text="고쳐 달라고 했어요").wait_for()
                    self.assertEqual(self.c.task(task)["holder"], "elm")
                    sent = self.words(f"사진처럼 고쳐 주세요 {engine} {width}")[0]
                    self.assertEqual((sent["task"], sent["files"][0]["name"], sent["files"][0]["thumb"]), (task, "synthetic.png", True))
                    self.assertEqual(errors, [])
                    page.context.close()

    def test_cancel_paste_refused_file_and_reopen(self):
        task = self.result("합성 취소", "합성 결과")
        errors = []
        page = self.at(self.browser, 390, f"#task/{task}", errors)
        form = self.open(page)
        form.locator("textarea").evaluate("""box => { box.focus(); const d = new DataTransfer(); d.items.add(new File(['image'], '붙여넣기.png', {type:'image/png'})); box.dispatchEvent(new ClipboardEvent('paste', {clipboardData:d, bubbles:true})); }""")
        form.get_by_text("붙여넣기.png").wait_for()
        form.get_by_role("button", name="취소").click()
        self.assertEqual(self.c.task(task)["view"], "review")
        form = self.open(page)
        self.assertEqual(form.locator(".tray li").count(), 0)
        form.locator("textarea").fill("합성 실패")
        self.attach(page, form, ("broken.png", b"not an image"))
        form.get_by_text("broken.png").wait_for()
        self.press(form)
        page.locator("#toast", has_text="확장자").wait_for()
        self.assertEqual(self.c.task(task)["view"], "review")
        self.assertEqual(form.locator("textarea").input_value(), "합성 실패")
        form.get_by_role("button", name="취소").click()
        page.get_by_role("button", name="수락하고 끝내기").click()
        page.locator("#toast", has_text="수락했어요").wait_for()
        page.get_by_role("button", name="다시 고쳐 달라고 하기").click()
        form = page.locator("form.reply").filter(has=page.get_by_role("button", name="파일 첨부"))
        form.locator("textarea").fill("다시 합성 수정")
        self.attach(page, form, ("again.txt", b"synthetic"))
        form.get_by_text("again.txt").wait_for()
        self.press(form)
        page.locator("#toast", has_text="고쳐 달라고 했어요").wait_for()
        self.assertEqual(self.c.task(task)["holder"], "elm")
        self.assertEqual([f["name"] for f in self.words("다시 합성 수정")[0]["files"]], ["again.txt"])
        self.assertEqual(errors, [])
        page.context.close()

    def test_words_alone_go_the_way_they_always_did(self):
        task = self.result("합성 글만", "합성 결과")
        errors, paths = [], []
        page = self.at(self.browser, 390, f"#task/{task}", errors)
        page.on("request", lambda r: r.method == "POST" and paths.append("/".join(r.url.split("/api/")[-1].split("/")[:1])))
        form = self.open(page)
        form.locator("textarea").fill("합성 글만 고쳐 주세요")
        self.press(form)
        page.locator("#toast", has_text="고쳐 달라고 했어요").wait_for()
        self.assertEqual([p for p in paths if p != "seen"], ["tasks"])
        self.assertEqual((self.c.task(task)["holder"], errors), ("elm", []))
        page.context.close()

    def test_two_tabs_each_hold_five_and_the_later_one_is_told(self):
        task = self.result("합성 두 탭", "합성 결과")
        errors, held = [], []
        one = self.at(self.browser, 1200, f"#task/{task}", errors)
        two = one.context.new_page()  # as a copied tab: the same cookies and storage
        two.set_default_timeout(8000)
        two.on("pageerror", lambda e: errors.append(str(e)))
        two.goto(self.url + f"#task/{task}")
        batches = []
        for n, page in enumerate((one, two)):
            page.route("**/api/wait*", lambda route: route.abort())  # neither hears of the other until it asks
            page.route("**/api/review-submit/*", lambda route: held.append(route))
            form = self.open(page)
            form.locator("textarea").fill(f"합성 탭 {n}")
            self.choose(page, form, 5, f"탭{n}")
            self.press(form)
            self.pump(page, n + 1, lambda: len(held))
            batches.append(held[n].request.post_data_json["batch"])
        self.assertEqual(len(self.drafts()), 10)  # the other tab's five did not use up this one's
        self.assertNotEqual(*batches)
        kept = one.evaluate("JSON.stringify([{...sessionStorage}, {...localStorage}])")
        self.assertFalse(any(batch in kept for batch in batches))
        held[0].continue_()
        one.locator("#toast", has_text="고쳐 달라고 했어요").wait_for()
        held[1].continue_()
        two.locator("#toast", has_text="바뀌").wait_for()
        self.pump(two, [], self.drafts)  # refused, so its own are taken back
        self.assertEqual([f["name"] for f in self.words("합성 탭 0")[0]["files"]], [f"탭0-{i}.txt" for i in range(5)])
        self.assertEqual(self.words("합성 탭 1"), [])
        self.assertEqual(errors, [])
        one.context.close()

    def test_a_page_left_with_three_or_five_uploaded_does_not_block_a_fresh_try(self):
        for count in (3, 5):
            with self.subTest(count=count):
                task = self.result(f"합성 새로고침 {count}", "합성 결과")
                errors, held, leaving = [], [], {"on": True}
                page = self.at(self.browser, 390, f"#task/{task}", errors)

                def hold(route, here):
                    if leaving["on"] and here:
                        held.append(route)  # never let through: the page goes away with it
                    else:
                        route.continue_()

                page.route("**/api/review-submit/*", lambda route: hold(route, True))
                page.route("**/api/review-upload", lambda route: hold(route, self.slot(route) == count))
                left = lambda: [f for f in self.drafts() if f[2].startswith(f"떠남{count}-")]
                form = self.open(page)
                form.locator("textarea").fill("합성 떠남")
                self.choose(page, form, 5, f"떠남{count}")
                self.press(form)
                self.pump(page, 1, lambda: len(held))
                before = left()
                self.assertEqual(len(before), count)
                page.reload()
                leaving["on"] = False
                form = self.open(page)
                self.assertEqual(form.locator(".tray li").count(), 0)
                form.locator("textarea").fill(f"합성 다시 {count}")
                self.choose(page, form, 5, f"다시{count}")
                self.press(form)
                page.locator("#toast", has_text="고쳐 달라고 했어요").wait_for()
                self.assertEqual(len(self.words(f"합성 다시 {count}")[0]["files"]), 5)
                self.assertEqual(left(), before)  # left to expire, not taken back by the next
                self.assertEqual(errors, [])
                page.context.close()

    def test_lost_answers_are_asked_again_under_the_same_name(self):
        for engine, browser in self.engines():
            for width in (390, 1200):
                with self.subTest(engine=engine, width=width):
                    words = f"합성 유실 {engine} {width}"
                    task = self.result(words + " 작업", "합성 결과")
                    errors, lose = [], {"upload": 2, "act": True}
                    page = self.at(browser, width, f"#task/{task}", errors)
                    uploads, acts = self.watch(page)

                    def upload(route):
                        if self.slot(route) == lose["upload"]:
                            lose["upload"] = None
                            route.fetch()  # it arrived; the answer does not
                            route.abort()
                        else:
                            route.continue_()

                    def act(route):
                        if lose.pop("act", False):
                            route.fetch()
                            route.abort()
                        else:
                            route.continue_()

                    page.route("**/api/wait*", lambda route: route.abort())
                    page.route("**/api/review-upload", upload)
                    page.route("**/api/review-submit/*", act)
                    form = self.open(page)
                    form.locator("textarea").fill(words)
                    self.choose(page, form, 5)
                    button = form.get_by_role("button", name="고쳐 달라고 하기", exact=True)
                    again = lambda: (page.locator("#toast", has_text="연결하지 못했어요").wait_for(), self.pump(page, True, button.is_enabled),
                                     page.evaluate("document.getElementById('toast').hidden = true"))
                    self.press(form)
                    again()
                    self.press(form)
                    again()
                    self.assertEqual(self.c.task(task)["holder"], "elm")  # saved, though the page does not know
                    self.press(form)
                    page.locator("#toast", has_text="고쳐 달라고 했어요").wait_for()
                    self.assertEqual([u[5] for u in uploads], [0, 1, 2, 2, 3, 4])  # only what had not answered
                    self.assertEqual(len({u[4] for u in uploads}), 1)
                    self.assertEqual((len(acts), acts[0]), (2, acts[1]))
                    self.assertEqual(len(self.words(words)), 1)
                    self.assertEqual(len(self.words(words)[0]["files"]), 5)
                    self.assertEqual(self.drafts(), [])
                    self.fits(page)
                    self.assertEqual(errors, [])
                    page.context.close()

    def test_changed_words_refusal_and_cancel_end_the_submission(self):
        task = self.result("합성 끝난 시도", "합성 결과")
        errors, offline = [], {"on": True}
        page = self.at(self.browser, 390, f"#task/{task}", errors)
        uploads, acts = self.watch(page)
        page.route("**/api/review-submit/*", lambda route: route.abort() if offline["on"] else route.continue_())
        form = self.open(page)
        form.locator("textarea").fill("합성 처음")
        self.choose(page, form, 2)
        self.press(form)
        page.locator("#toast", has_text="연결하지 못했어요").wait_for()
        self.assertEqual(len(self.drafts()), 2)  # kept for asking again
        form.locator("textarea").fill("합성 고친 말")
        self.press(form)
        self.pump(page, 2, lambda: len(acts))
        self.assertNotEqual(acts[0]["batch"], acts[1]["batch"])  # other words: another submission, and the earlier one's files are taken back
        self.pump(page, {acts[1]["batch"]}, lambda: {f[0] for f in self.drafts()})
        form.get_by_role("button", name="취소").click()
        self.pump(page, [], self.drafts)
        form = self.open(page)
        form.locator("textarea").fill("합성 거절")
        self.choose(page, form, 1, "깨진")
        self.attach(page, form, ("broken.png", b"not an image"))
        offline["on"] = False
        for _ in range(2):
            before = len(uploads)
            self.press(form)
            self.pump(page, before + 2, lambda: len(uploads))
            page.locator("#toast", has_text="확장자").wait_for()
            self.pump(page, [], self.drafts)
            page.evaluate("document.getElementById('toast').hidden = true")
        self.assertNotEqual(uploads[-1][4], uploads[-3][4])  # refused: pressing again is a new submission
        form.get_by_role("button", name="‘broken.png’ 빼기").click()
        self.attach(page, form, *[(f"여섯-{i}.txt", b"synthetic") for i in range(5)])
        page.locator("#toast", has_text="5개까지").wait_for()  # one submission still holds five
        self.assertEqual(form.locator(".tray li").count(), 1)
        self.press(form)
        page.locator("#toast", has_text="고쳐 달라고 했어요").wait_for()
        self.assertEqual(len(self.words("합성 거절")[0]["files"]), 1)
        self.assertEqual(errors, [])
        page.context.close()

    def test_a_screen_that_learns_of_the_change_first_does_not_call_it_unsent(self):
        task = self.result("합성 먼저 갱신", "합성 결과")
        errors = []
        page = self.at(self.browser, 390, f"#task/{task}", errors)
        page.route("**/api/review-submit/*", lambda route: (route.fetch(), route.abort()))
        form = self.open(page)
        form.locator("textarea").fill("합성 갱신 전")
        self.choose(page, form, 1)
        self.press(form)
        page.get_by_text("보냈는지 확인하지 못했어요").wait_for()  # the screen redrew by itself and the form is gone
        self.assertEqual(page.get_by_text("보내지 않았습니다").count(), 0)
        self.assertEqual(len(self.words("합성 갱신 전")), 1)
        self.assertEqual(errors, [])
        page.context.close()


if __name__ == "__main__":
    unittest.main()
