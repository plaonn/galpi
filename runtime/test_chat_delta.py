"""Exact reconstruction and bounded fallback for synthetic chat deltas."""

from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest

import httpx

from chat import Chats
from chat_delta import ChatDeltas, encode
from hooks import Hooks
from store import Refused, Store
import test_ui
import view_marks


def revisions(chats, rows):
    return chats.view_signals([int(row["id"][2:]) for row in rows])


class ChatDelta(unittest.TestCase):
    def test_changed_removed_and_new_fields_reconstruct_exactly(self):
        cache = ChatDeltas()
        before = {"chat": {"id": "H-1"}, "old": 1, "messages": [
            {"id": i, "text": "합성" * 100, "read": False} for i in range(10)]}
        after = {"chat": {"id": "H-1"}, "new": None, "messages": [
            *before["messages"][1:9], {"id": 9, "text": "바뀜", "read": True}, {"id": 10, "text": "새 글"}]}
        self.assertIsNone(cache.answer("/api/chats/H-1?", None, "a", before, encode(before)))
        patch = json.loads(cache.answer("/api/chats/H-1?", "a", "b", after, encode(after)))
        messages = {m["id"]: m for m in before["messages"]}
        messages.update({m["id"]: m for m in patch["messages"]["set"]})
        rebuilt = dict(before)
        for key in patch["remove"]:
            rebuilt.pop(key)
        rebuilt.update(patch["set"])
        rebuilt["messages"] = [messages[i] for i in patch["messages"]["order"]]
        self.assertEqual(rebuilt, after)

    def test_unknown_base_other_path_and_oversized_entries_fall_back(self):
        cache = ChatDeltas(limit=100)
        small = {"messages": [{"id": 1, "text": "a"}]}
        cache.answer("one", None, "a", small, encode(small))
        self.assertIsNone(cache.answer("two", "a", "b", small, encode(small)))
        large = {"messages": [{"id": 2, "text": "x" * 1000}]}
        cache.answer("one", "a", "c", large, encode(large))
        self.assertNotIn(("one", "c"), cache.entries)
        self.assertLessEqual(cache.size, cache.limit)


class LongHistory(test_ui.Page):
    def check_revision_changes_with_view(self, branch, action):
        before_view = self.c.show(branch)
        before = revisions(self.c, self.c.state()["chats"])[branch]
        action()
        after_view = self.c.show(branch)
        after = revisions(self.c, self.c.state()["chats"])[branch]
        before_view.pop("now", None)
        after_view.pop("now", None)
        self.assertNotEqual(before_view, after_view)
        self.assertNotEqual(before, after)

    def test_revision_tracks_cards_steps_standing_and_file_access(self):
        self.c.registered = lambda who: f"synthetic registration {who}"
        self.c.state()
        branch = self.below("H-1", "합성 변경 요약")
        step = self.c.steps("elm", branch)
        self.check_revision_changes_with_view(branch, lambda: self.c.change_steps(
            "elm", branch, step["version"], "합성 이유", [{"do": "add", "text": "합성 걸음"}]))
        self.check_revision_changes_with_view(branch, lambda: self.c.standing_create(
            "user", branch, "합성 역할", "합성 설명", user_direct=True))
        standing = self.c.show(branch)["standing"][0]["id"]
        self.check_revision_changes_with_view(branch, lambda: self.c.standing_end(
            "user", standing, "합성 종료", user_direct=True))
        held = self.c.reserve(branch, "합성.txt", 1)
        self.c.part_path(held["stored"]).write_bytes(b"x")
        file = self.c.stage(held)["id"]
        self.c.say(branch, "합성 파일", files=[file], cards=[])
        self.check_revision_changes_with_view(branch, lambda: self.c.share(file, "elm", False))
        task = self.take("합성 선택 작업")
        self.check_revision_changes_with_view("H-1", lambda: self.c.propose(
            "elm", task, "합성 선택", ["가", "나"], "", "합성 이유", "choice"))
        self.check_revision_changes_with_view("H-1", lambda: self.c.decide("D-1", "가"))

    def test_default_window_and_revision_scan_are_bounded(self):
        self.c.state()
        branch = self.below("H-1", "합성 긴 대화")
        ident = int(branch[2:])
        self.s._run(lambda db, now: db.executemany(
            "INSERT INTO messages(chat,sender,text,at) VALUES(?,?,?,?)",
            [(ident, "elm", f"합성 {i}", now) for i in range(350)]))
        shown = self.c.show(branch)
        self.assertEqual(len(shown["messages"]), 300)
        first = shown["messages"][0]["id"]
        older = self.c.show(branch, since=first - 20)["messages"]
        self.assertGreater(len(older), 300)
        self.assertLessEqual(older[0]["id"], first - 20)
        # The signal costs the notes written since the last one, not a reading of any conversation.
        self.s._run(lambda db, now: db.execute("UPDATE messages SET handled_at=? WHERE id=?", (now, first - 1)))
        ran = []
        look = self.s._look
        held = self.s.watcher.held

        def traced(work):
            def inside(db, now):
                db.set_trace_callback(ran.append)
                try:
                    return work(db, now)
                finally:
                    db.set_trace_callback(None)
            return look(inside)

        self.s._look = traced
        if held is not None:
            held.set_trace_callback(ran.append)
        try:
            self.c.view_signals(list(range(1, 200)))
        finally:
            self.s._look = look
            if held is not None:
                held.set_trace_callback(None)
        self.assertTrue(ran)
        # Only PRAGMA data_version / schema_version on the kept writer: bounded and never reading messages.
        self.assertLessEqual(len(ran), 2, ran)
        self.assertEqual([q for q in ran if "messages" in q], [])

    def test_the_served_list_carries_a_signal_that_follows_its_conversation(self):
        self.c.state()
        branch = self.below("H-1", "합성 목록")
        headers = {"X-Step-Homes": "1"}
        read = lambda: {row["id"]: row.get("cache_revision") for row in httpx.get(self.url + "api/state", headers=headers).json()["chats"]}
        httpx.get(self.url + f"api/chats/{branch}", headers=headers)
        before = read()
        self.assertTrue(all(before.values()), before)
        self.c.say(branch, "합성 새 말", cards=[])
        self.s.changes.bump()
        after = read()
        self.assertNotEqual(after[branch], before[branch])

    def test_what_changes_in_one_conversation_marks_every_other_that_shows_it(self):
        self.c.state()
        one, two = self.below("H-1", "합성 하나"), self.below("H-1", "합성 둘")
        inner = self.below(one, "합성 하나의 하위")
        every = ("H-1", one, two, inner)
        self.c.say(one, "합성 부탁", cards=[])
        words = self.c.read(one)["waiting"][-1]["id"]
        task = self.c.reply("elm", one, [words], "네", "taking", "합성 일", "지어낸 합의",
                            datetime.now(timezone.utc) + timedelta(hours=3))["task"]["id"]

        def views():
            out = {}
            for chat in every:
                view = self.c.show(chat)
                view.pop("now")
                for known in view["tasks"].values():  # tokens only sent back with a press, never drawn
                    known.get("review_terms", {}).pop("seen", None)
                for card in view["decisions"] + view["questions"]:
                    card.pop("upto", None)
                out[chat] = view
            return out

        def signal():
            return self.c.view_signals([int(chat[2:]) for chat in every])

        for name, change in (
                ("a child renamed, as its parent lists it", lambda: self.c.change("user", inner, "합성 새 이름")),
                ("a card of a task, on the conversation it came from", lambda: self.c.propose("elm", task, "합성 선택", ["가", "나"], "", "합성 이유", "choice")),
                ("the card answered", lambda: self.c.decide("D-1", "가")),
                ("the task moved to a sibling", lambda: self.c.shift(task, two, one, 1, 0)),
                ("a note on the moved task", lambda: self.s.note("elm", task, "합성 기록")),
                ("a branch put away", lambda: self.c.change("user", inner, "", True, True)),
                ("and taken out again", lambda: self.c.change("user", inner, "", False)),
                ("the parent renamed", lambda: self.c.change("user", one, "합성 윗갈래 새 이름")),
                ("an assistant read receipt", lambda: self.c.read(two, me="elm")),
        ):
            with self.subTest(name):
                before, was = views(), signal()
                change()
                after, now = views(), signal()
                changed = [chat for chat in every if before[chat] != after[chat]]
                self.assertEqual([chat for chat in changed if was[chat] == now[chat]], [])

    def test_every_table_is_either_watched_or_set_apart(self):
        tables = self.s._look(lambda db, now: {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")})
        self.assertEqual(tables - set(view_marks.KEYS) - view_marks.APART, set())

    def test_review_draft_membership_changes_mark_task_and_file_conversations_only(self):
        self.c.registered = lambda who: f"synthetic registration {who}"
        self.c.state()
        one, two, other = (self.below("H-1", name) for name in ("합성 작업", "합성 파일", "무관한 대화"))
        self.c.say(one, "합성 요청", cards=[])
        message = self.c.read(one)["waiting"][-1]["id"]
        task = self.c.reply("elm", one, [message], "네", "taking", "합성 작업", "완료", datetime.now(timezone.utc) + timedelta(hours=3))["task"]["id"]
        held = self.c.reserve(two, "합성.txt", 1)
        self.c.part_path(held["stored"]).write_bytes(b"x")
        file = self.c.stage(held)["id"]
        for chat in (one, two, other):
            self.c.show(chat)
        ids = [int(chat[2:]) for chat in (one, two, other)]
        signal = lambda: self.c.view_signals(ids)
        self.assertEqual([f["id"] for f in self.c.show(two)["staged"]], [file])
        before = signal()
        # The relation alone changes the tray; no files row is touched. A task and a file can be in different conversations after a move.
        self.s._run(lambda db, now: db.execute("INSERT INTO review_file_drafts VALUES(?,?,?,?,?)", (int(file[2:]), int(task[2:]), 1, "return", "synthetic")))
        after = signal()
        self.assertNotIn("staged", self.c.show(two))
        self.assertNotEqual(after[one], before[one])
        self.assertNotEqual(after[two], before[two])
        self.assertEqual(after[other], before[other])
        self.s._run(lambda db, now: db.execute("DELETE FROM review_file_drafts WHERE file=?", (int(file[2:]),)))
        last = signal()
        self.assertEqual([f["id"] for f in self.c.show(two)["staged"]], [file])
        self.assertNotEqual(last[one], after[one])
        self.assertNotEqual(last[two], after[two])
        self.assertEqual(last[other], after[other])

    def test_review_upload_lifecycle_marks_only_its_conversation(self):
        import files
        self.c.registered = lambda who: f"synthetic registration {who}"
        self.c.state()
        one, other = self.below("H-1", "합성 검수"), self.below("H-1", "무관한 대화")
        self.c.say(one, "합성 요청", cards=[])
        message = self.c.read(one)["waiting"][-1]["id"]
        task = self.c.reply("elm", one, [message], "네", "taking", "합성 작업", "완료", datetime.now(timezone.utc) + timedelta(hours=3))["task"]["id"]
        self.s.done("elm", task, 1, "completed", "합성 결과")
        t = self.c.task(task)
        scope = (int(task[2:]), t["turn"], "return", t["review_card"])
        for chat in (one, other):
            self.c.show(chat)
        read_before = self.s._look(lambda db, now: db.execute("SELECT read FROM chats WHERE id=?", (int(one[2:]),)).fetchone()[0])
        ids = [int(one[2:]), int(other[2:])]
        signal = lambda: self.c.view_signals(ids)
        def changed(action):
            before = signal()
            out = action()
            after = signal()
            self.assertNotEqual(before[one], after[one])
            self.assertEqual(before[other], after[other])
            return out
        held = changed(lambda: self.c.reserve(one, "합성.txt", 1, scope))
        self.c.part_path(held["stored"]).write_bytes(b"x")
        staged = changed(lambda: self.c.stage(held))
        self.assertNotIn("staged", self.c.show(one))
        changed(lambda: self.c.act(task, t["turn"], "return", "합성 수정", card=t["review_card"], files=[staged["id"]]))
        self.assertEqual(self.c.task(task)["holder"], "elm")
        message = next(m for m in self.c.show(one)["messages"] if m["text"] == "합성 수정")
        self.assertEqual(message["files"][0]["id"], staged["id"])
        self.assertEqual(self.s._look(lambda db, now: db.execute("SELECT read FROM chats WHERE id=?", (int(one[2:]),)).fetchone()[0]), read_before)

        # A second review draft expires without being sent or entering the ordinary tray.
        self.s.done("elm", task, self.c.task(task)["turn"], "completed", "다시 합성 결과")
        t = self.c.task(task)
        scope = (int(task[2:]), t["turn"], "return", t["review_card"])
        held = changed(lambda: self.c.reserve(one, "만료.txt", 1, scope))
        self.c.part_path(held["stored"]).write_bytes(b"x")
        changed(lambda: self.c.stage(held))
        changed(lambda: self.s._run(lambda db, now: self.c._expired(db, now + files.STAGED_FOR + 1)))
        self.assertNotIn("staged", self.c.show(one))

    def test_ordinary_upload_lifecycle_remains_scoped(self):
        import files
        self.c.registered = lambda who: f"synthetic registration {who}"
        self.c.state()
        one, other = self.below("H-1", "합성 파일"), self.below("H-1", "무관한 대화")
        for chat in (one, other):
            self.c.show(chat)
        ids = [int(one[2:]), int(other[2:])]
        signal = lambda: self.c.view_signals(ids)
        def changed(action):
            before = signal()
            out = action()
            after = signal()
            self.assertNotEqual(before[one], after[one])
            self.assertEqual(before[other], after[other])
            return out
        held = changed(lambda: self.c.reserve(one, "보낼 파일.txt", 1))
        self.c.part_path(held["stored"]).write_bytes(b"x")
        staged = changed(lambda: self.c.stage(held))
        self.assertEqual([f["id"] for f in self.c.show(one)["staged"]], [staged["id"]])
        changed(lambda: self.c.say(one, "합성 파일", files=[staged["id"]], cards=[]))
        self.assertNotIn("staged", self.c.show(one))
        self.assertEqual(self.c.show(one)["messages"][-1]["files"][0]["id"], staged["id"])
        held = changed(lambda: self.c.reserve(one, "만료할 파일.txt", 1))
        self.c.part_path(held["stored"]).write_bytes(b"x")
        changed(lambda: self.c.stage(held))
        changed(lambda: self.s._run(lambda db, now: self.c._expired(db, now + files.STAGED_FOR + 1)))
        self.assertNotIn("staged", self.c.show(one))

    def test_a_write_from_another_connection_is_noted_and_the_unmapped_marks_all(self):
        self.c.state()
        one, two = self.below("H-1", "합성 하나"), self.below("H-1", "합성 둘")
        self.c.show(one), self.c.show(two)
        ids = [int(one[2:]), int(two[2:])]
        read = lambda: self.c.view_signals(ids)
        # Zero persistent schema objects added to the records file.
        schema = self.s._look(lambda db, now: [r[0] for r in db.execute(
            "SELECT name FROM sqlite_master WHERE name LIKE 'view\\_mark%' ESCAPE '\\' OR name='view_note'")])
        self.assertEqual(schema, [])
        # Normal server write marks only the affected conversation (no global cache flush).
        before = read()
        self.c.say(one, "안에서", cards=[])
        middle = read()
        self.assertNotEqual(middle[one], before[one])
        self.assertEqual(middle[two], before[two])
        # Unmapped event write marks all conversations.
        self.s._run(lambda db, now: db.execute("INSERT INTO events(at,actor,ref,action,turn,data) VALUES(1,'system','모르는 것','x',1,'{}')"))
        after_unmapped = read()
        self.assertTrue(all(after_unmapped[k] != middle[k] for k in (one, two)))
        # External raw connection write is caught via PRAGMA data_version and conservatively marks all.
        with closing(sqlite3.connect(self.s.path, isolation_level=None)) as other:
            other.execute("INSERT INTO messages(chat,sender,text,at) VALUES(?,'elm','밖에서',1)", (ids[0],))
        after_ext = read()
        self.assertTrue(all(after_ext[k] != after_unmapped[k] for k in (one, two)))

    def test_hooks_checkpoint_and_rollback_do_not_flush_unrelated_signals(self):
        self.c.state()
        one, two = self.below("H-1", "합성 하나"), self.below("H-1", "합성 둘")
        self.c.show(one), self.c.show(two)
        ids = [int(one[2:]), int(two[2:])]
        hooks = Hooks(self.s, "https://galpi.example")
        before = self.c.view_signals(ids)
        hooks.link("elm")
        hooks.read_inbox("elm")
        self.s.reader.emptied = None
        self.s.reader.empty_log()
        self.assertEqual(self.c.view_signals(ids), before)
        with self.assertRaises(Refused):
            def fail(db, now):
                db.execute("INSERT INTO messages(chat,sender,text,at) VALUES(?,'elm','되돌릴 말',?)", (ids[0], now))
                raise Refused("롤백")
            self.s._run(fail)
        self.assertEqual(self.c.view_signals(ids), before)

    def test_external_column_drop_and_file_replacement_remain_safe(self):
        self.c.state()
        one = self.below("H-1", "합성 이행")
        self.c.show(one)
        ids = [int(one[2:])]
        before = self.c.view_signals(ids)
        with closing(sqlite3.connect(self.s.path, isolation_level=None)) as other:
            other.executescript("DROP INDEX messages_about; ALTER TABLE messages DROP COLUMN about;")
        after_drop = self.c.view_signals(ids)
        self.assertNotEqual(after_drop, before)
        # Writing after an external column drop rebuilds TEMP triggers defensively without crashing.
        self.s._run(lambda db, now: db.execute("INSERT INTO messages(chat,sender,text,at) VALUES(?,'elm','이행 중',?)", (ids[0], now)))
        after_write = self.c.view_signals(ids)
        self.assertNotEqual(after_write, after_drop)
        # Replacing the records file resets epoch so every conversation reloads.
        with tempfile.TemporaryDirectory() as folder:
            copy = Path(folder) / "copy.sqlite3"
            with closing(sqlite3.connect(self.s.path)) as src, closing(sqlite3.connect(copy)) as dst:
                src.backup(dst)
            os.replace(copy, self.s.path)
        after_replace = self.c.view_signals(ids)
        self.assertNotEqual(after_replace[one].split(".")[0], after_write[one].split(".")[0])

    def test_rollback_integrity_error_and_partial_settle_boundaries(self):
        self.c.state()
        one, two = self.below("H-1", "합성 롤백 하나"), self.below("H-1", "합성 롤백 둘")
        self.c.show("H-1"), self.c.show(one), self.c.show(two)
        ids = [1, int(one[2:]), int(two[2:])]
        before = self.c.view_signals(ids)
        # IntegrityError after a trigger already fired discards pending marks.
        with self.assertRaises(sqlite3.IntegrityError):
            def boom(db, now):
                db.execute("INSERT INTO messages(chat,sender,text,at) VALUES(?,'elm','실패할 말',?)", (ids[1], now))
                db.execute("INSERT INTO tasks(id,title,goal,done_when,requester,worker,review,state,turn,created_at) VALUES(1,'x','x','x','user','elm',1,'bad',1,?)", (now,))
            self.s._run(boom)
        self.assertEqual(self.c.view_signals(ids), before)
        # Tx1 (_settle) commits an overdue watch task on H-1 while Tx2 (work) writes to `two` and rolls back.
        real = self.s.clock
        t0 = int(real())
        self.s.clock = lambda: t0
        try:
            w = self.s.start_watch("elm", "합성 감시", "대상", "조건", 1,
                                   datetime.fromtimestamp(t0 + 600, timezone.utc), 1, "elm", True)["watch"]["id"]
            self.s.clock = lambda: t0 + 300  # watch run now overdue -> _settle creates overdue task in Tx1
            before_partial = self.c.view_signals(ids)
            with self.assertRaises(Refused):
                def fail_tx2(db, now):
                    db.execute("INSERT INTO messages(chat,sender,text,at) VALUES(?,'elm','취소될 말',?)", (ids[2], now))
                    raise Refused("Tx2 롤백")
                self.s._run(fail_tx2)
            after_partial = self.c.view_signals(ids)
            # Tx1 committed watch-overdue task (recorded in Marks.stamp), while Tx2's rolled-back write to `two` was discarded.
            settled_tasks = self.s._look(lambda db, now: [f"T-{r[0]}" for r in db.execute("SELECT id FROM tasks WHERE run IS NOT NULL")])
            self.assertTrue(settled_tasks)
            self.assertTrue(any(k in self.c.marks.stamp for k in settled_tasks))
            self.assertEqual(after_partial[two], before_partial[two])
            self.assertEqual(after_partial[one], before_partial[one])
        finally:
            self.s.clock = real
        # Hooks._write rollback also discards cleanly and leaves signals unchanged.
        hooks = Hooks(self.s, "https://galpi.example")
        before_hook = self.c.view_signals(ids)
        with self.assertRaises(RuntimeError):
            with hooks._write() as db:
                db.execute("INSERT INTO links VALUES('elm','rolled-back-key')")
                raise RuntimeError("hook rollback")
        self.assertEqual(self.c.view_signals(ids), before_hook)

    def test_parallel_writers_and_reentrant_clock_preserve_per_branch_signals(self):
        self.c.state()
        branches = [self.below("H-1", f"합성 병렬 {i}") for i in range(5)]
        for b in branches:
            self.c.show(b)
        ids = [int(b[2:]) for b in branches]
        before = self.c.view_signals(ids)
        errors = []
        barrier = threading.Barrier(6)

        def writer(branch, idx):
            try:
                barrier.wait(5)
                for n in range(4):
                    self.c.say(branch, f"병렬 말 {idx}-{n}", cards=[])
            except BaseException as e:
                errors.append(e)

        def reader():
            try:
                barrier.wait(5)
                for _ in range(10):
                    self.c.view_signals(ids)
            except BaseException as e:
                errors.append(e)

        threads = [threading.Thread(target=writer, args=(branches[i], i)) for i in range(4)] + [threading.Thread(target=reader) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(15)
            self.assertFalse(t.is_alive())
        self.assertEqual(errors, [])
        after = self.c.view_signals(ids)
        for i in range(4):
            self.assertNotEqual(after[branches[i]], before[branches[i]])
        self.assertEqual(after[branches[4]], before[branches[4]])

        # Reentrant Store._run triggered inside clock() writes branches[0] while outer writes branches[1]; branches[4] stays unchanged.
        mid = self.c.view_signals(ids)
        real_clock = self.s.clock
        nested_once = [False]

        def reentrant_clock():
            now = real_clock()
            if not nested_once[0]:
                nested_once[0] = True
                self.s.clock = real_clock
                self.c.say(branches[0], "시계 안 중첩 말", cards=[])
            return now

        self.s.clock = reentrant_clock
        try:
            self.c.say(branches[1], "바깥 말", cards=[])
        finally:
            self.s.clock = real_clock
        after_re = self.c.view_signals(ids)
        self.assertNotEqual(after_re[branches[0]], mid[branches[0]])
        self.assertNotEqual(after_re[branches[1]], mid[branches[1]])
        self.assertEqual(after_re[branches[4]], mid[branches[4]])

    def test_lazy_writer_close_second_store_and_fork_lifecycle(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "life.sqlite3"
            # Standalone Store keeps no watcher and folds WAL on write close.
            plain = Store(path, lambda: {"elm"})
            self.assertIsNone(plain.watcher)
            plain.save_memo("elm", "독립 메모", "내용", ["합성"])
            self.assertFalse(Path(f"{path}-wal").exists())
            plain.close()

            # Chats attaches Watcher lazily (held is None until first read/write).
            s1 = Store(path, lambda: {"elm"})
            c1 = Chats(s1)
            self.assertIsNotNone(s1.watcher)
            self.assertIsNone(s1.watcher.held)
            c1.state()
            self.assertIsNotNone(s1.watcher.held)
            b1 = c1.open("elm", "합성 수명")["id"]
            c1.show(b1)
            ids = [int(b1[2:])]
            before = c1.view_signals(ids)

            # Separate Store on the same file writes -> s1 detects via PRAGMA data_version.
            s2 = Store(path, lambda: {"elm"})
            c2 = Chats(s2)
            c2.say(b1, "다른 Store에서 쓴 말", cards=[])
            s2.close()
            after_other_store = c1.view_signals(ids)
            self.assertNotEqual(after_other_store, before)

            # Store.close() closes both reader and watcher, folding WAL/SHM away, and post-close calls do not re-leak held.
            s1.close()
            self.assertIsNone(s1.watcher.held)
            self.assertFalse(Path(f"{path}-wal").exists())
            self.assertFalse(Path(f"{path}-shm").exists())
            c1.say(b1, "닫힌 뒤 쓴 말", cards=[])
            self.assertIsNone(s1.watcher.held)

        # Fork safety verified in a clean single-threaded subprocess: child detaches parent fd & resets epoch, parent stays intact.
        code = (
            "import os, sys, tempfile; from pathlib import Path; "
            "from store import Store; from chat import Chats; "
            "d = tempfile.TemporaryDirectory(); p = Path(d.name) / 'f.sqlite3'; "
            "s = Store(p, lambda: {'elm'}); c = Chats(s); c.state(); b = c.open('elm', '갈래')['id']; "
            "c.show(b); ids = [int(b[2:])]; parent_sig = c.view_signals(ids)[b]; parent_epoch = parent_sig.split('.')[0]; "
            "r_fd, w_fd = os.pipe(); pid = os.fork()\n"
            "if pid == 0:\n"
            "    os.close(r_fd)\n"
            "    child_sig = c.view_signals(ids)[b]\n"
            "    c.say(b, '자식에서 쓴 말', cards=[])\n"
            "    child_after = c.view_signals(ids)[b]\n"
            "    ok = (child_sig.split('.')[0] != parent_epoch and child_after != child_sig)\n"
            "    os.write(w_fd, b'OK' if ok else f'BAD:{parent_sig}:{child_sig}:{child_after}'.encode())\n"
            "    os.close(w_fd); s.close(); os._exit(0)\n"
            "os.close(w_fd); msg = os.read(r_fd, 256); os.close(r_fd); _, st = os.waitpid(pid, 0)\n"
            "assert st == 0 and msg == b'OK', (st, msg)\n"
            "parent_after = c.view_signals(ids)[b]\n"
            "assert parent_after != parent_sig, (parent_sig, parent_after)\n"
            "s.close(); d.cleanup(); print('FORK_OK')\n"
        )
        env = os.environ | {"PYTHONPATH": str(Path(__file__).resolve().parent)}
        got = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=20)
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertIn("FORK_OK", got.stdout)

    def test_inplace_restore_read_lock_checkpoint_and_apart_isolation(self):
        self.c.state()
        one, two = self.below("H-1", "합성 복원 하나"), self.below("H-1", "합성 복원 둘")
        self.c.show(one), self.c.show(two)
        ids = [int(one[2:]), int(two[2:])]
        with tempfile.TemporaryDirectory() as folder:
            snap = Path(folder) / "snap.sqlite3"
            # External read-only connect + sqlite3.backup(snap) must NOT advance signals.
            before = self.c.view_signals(ids)
            with closing(sqlite3.connect(Path(self.s.path).resolve().as_uri() + "?mode=ro", uri=True)) as ro:
                ro.execute("SELECT COUNT(*) FROM messages").fetchone()
            with closing(sqlite3.connect(self.s.path)) as src, closing(sqlite3.connect(snap)) as dst:
                src.backup(dst)
            self.assertEqual(self.c.view_signals(ids), before)

            # Routine internal APART writes (memo, hide/unhide, watch) must NOT advance conversation signals.
            self.s.save_memo("elm", "합성 메모", "본문", ["합성"])
            self.c.hide("elm", True)
            self.c.hide("elm", False)
            self.assertEqual(self.c.view_signals(ids), before)

            # WAL checkpoint while another connection holds a read lock does not block and does not flush signals.
            self.c.say(one, "로그 남김", cards=[])
            after_say = self.c.view_signals(ids)
            self.assertNotEqual(after_say[one], before[one])
            self.assertEqual(after_say[two], before[two])
            with closing(sqlite3.connect(self.s.path, isolation_level=None)) as holder:
                holder.execute("BEGIN")
                holder.execute("SELECT COUNT(*) FROM messages").fetchone()
                self.s.reader.emptied = None
                self.s.reader.empty_log()
                self.assertEqual(self.c.view_signals(ids), after_say)
                holder.execute("ROLLBACK")
            # Once read lock is released, empty_log truncates WAL without bumping signals.
            self.s.reader.emptied = None
            self.s.reader.empty_log()
            self.assertEqual(self.c.view_signals(ids), after_say)
            wal = Path(f"{self.s.path}-wal")
            if wal.exists():
                self.assertEqual(wal.stat().st_size, 0)

            # In-place sqlite3.backup() restore (same inode) advances data_version and invalidates all conversations.
            ino_before = os.stat(self.s.path).st_ino
            with closing(sqlite3.connect(snap)) as src, closing(sqlite3.connect(self.s.path)) as dst:
                src.backup(dst)
            self.assertEqual(os.stat(self.s.path).st_ino, ino_before)
            after_restore = self.c.view_signals(ids)
            self.assertTrue(all(after_restore[k] != after_say[k] for k in (one, two)))

    def test_signal_preserves_seen_and_action_token_freshness_across_children(self):
        self.c.state()
        one, two = self.below("H-1", "합성 권한 갈래"), self.below("H-1", "합성 무관 갈래")
        self.c.say(one, "합성 일 부탁", cards=[])
        msg_id = self.c.read(one)["waiting"][-1]["id"]
        parent_task = self.c.reply("elm", one, [msg_id], "맡겠습니다", "taking", "부모 일", "완료",
                                   datetime.now(timezone.utc) + timedelta(hours=3))["task"]["id"]
        child_task = self.s.create_task("elm", "자식 일", "목표", "완료", "elm", parent=parent_task)["task"]["id"]
        self.c.show(one), self.c.show(two)
        ids = [int(one[2:]), int(two[2:])]
        # view_signals never marks anything seen (chats.read stays 0).
        read_before = self.s._look(lambda db, now: db.execute("SELECT read FROM chats WHERE id=?", (ids[0],)).fetchone()[0])
        sig0 = self.c.view_signals(ids)
        read_after = self.s._look(lambda db, now: db.execute("SELECT read FROM chats WHERE id=?", (ids[0],)).fetchone()[0])
        self.assertEqual(read_before, read_after)

        # Permission question on child task invalidates parent conversation `one` without touching `two`.
        self.c.contact("elm", "question", "권한", "이 작업 진행해도 될까요?", ref=child_task, asks="permission")
        sig1 = self.c.view_signals(ids)
        self.assertNotEqual(sig1[one], sig0[one])
        self.assertEqual(sig1[two], sig0[two])

        # Decision card token (`upto`) freshness remains strictly enforced.
        self.c.propose("elm", parent_task, "색 고르기", ["가", "나"], "", "합성 이유", "choice")
        view1 = self.c.show(one)
        stale_upto = view1["decisions"][0]["upto"]
        sig2 = self.c.view_signals(ids)
        self.assertNotEqual(sig2[one], sig1[one])
        self.assertEqual(sig2[two], sig1[two])
        # Assistant message advances `upto`; stale `seen` token must still be refused.
        self.c.contact("elm", "notice", "안내", "중간 안내입니다", ref=parent_task, chat=one)
        sig3 = self.c.view_signals(ids)
        self.assertNotEqual(sig3[one], sig2[one])
        self.assertEqual(sig3[two], sig2[two])
        with self.assertRaisesRegex(Refused, "그 사이 비서가 한 말이 있어"):
            self.c.decide("D-1", "가", seen=stale_upto)
        # Fresh token succeeds and advances `one` without touching `two`.
        fresh_upto = self.c.show(one)["decisions"][0]["upto"]
        self.c.decide("D-1", "가", seen=fresh_upto)
        sig4 = self.c.view_signals(ids)
        self.assertNotEqual(sig4[one], sig3[one])
        self.assertEqual(sig4[two], sig3[two])

    def test_moved_task_message_side_receipt_marks_current_branch(self):
        """PR56: classifying a user message from a moved task's former branch logs a message-* event that changes the current branch's review_terms."""
        self.c.state()
        origin, dest, other = self.below("H-1", "합성 원래"), self.below("H-1", "합성 이동"), self.below("H-1", "합성 무관")
        self.c.say(origin, "합성 일 부탁", cards=[])
        asked_id = self.c.read(origin)["waiting"][-1]["id"]
        task = self.c.reply("elm", origin, [asked_id], "맡겠습니다", "taking", "옮길 일", "완료",
                            datetime.now(timezone.utc) + timedelta(hours=3))["task"]["id"]
        self.c.shift(task, dest, origin, 1, 0)
        # User speaks in the former branch `origin`; PR56 routes it to `task`'s review_inputs.
        self.c.say(origin, "이전 갈래 추가 말", cards=[])
        former_msg = self.c.read(origin)["waiting"][-1]["id"]
        self.c.show(dest), self.c.show(other)
        ids = [int(dest[2:]), int(other[2:])]
        before = self.c.view_signals(ids)
        # Classifying `former_msg` as `no_effect` writes an event on ref='message-<id>' (not T-<id>) and must invalidate `dest`, not `other`.
        self.c.record_review_term("elm", task, 1, "no_effect", former_msg, "이전 갈래 추가 말", 0, len("이전 갈래 추가 말"), reason="합성 대조")
        after = self.c.view_signals(ids)
        self.assertNotEqual(after[dest], before[dest])
        self.assertEqual(after[other], before[other])

    def test_the_first_list_after_a_start_already_knows_about_sent_files(self):
        """Whether kept files can be trusted is settled once. A list made before that would differ from the next one in every row."""
        self.c.state()
        ident = [int(self.below("H-1", "합성 시작")[2:])]
        started = type(self.c)(self.s)
        self.assertIsNone(started.trusted)
        first = started.view_signals(ident)
        started.show(f"H-{ident[0]}")
        self.assertEqual(started.view_signals(ident), first)

    def test_what_is_opened_far_below_a_task_marks_the_conversation_of_that_task(self):
        """A card above hangs on whatever is unsettled below it, also where its conversation never showed the work below."""
        self.c.state()
        branch = self.below("H-1", "합성 위")
        ident = [int(branch[2:])]
        self.c.say(branch, "합성 부탁", cards=[])
        words = self.c.read(branch)["waiting"][-1]["id"]
        top = self.c.reply("elm", branch, [words], "네", "taking", "위 일", "지어낸 합의",
                           datetime.now(timezone.utc) + timedelta(hours=3))["task"]["id"]
        child = self.s.create_task("elm", "아래", "목표", "완료", "elm", parent=top)["task"]["id"]
        self.c.show(branch)
        before = self.c.view_signals(ident)
        grandchild = self.s.create_task("elm", "더 아래", "목표", "완료", "elm", parent=child)["task"]["id"]
        after = self.c.view_signals(ident)
        self.assertNotEqual(after, before)
        self.s._run(lambda db, now: db.execute(
            "INSERT INTO decisions(task,actor,title,options,advice,reason,at) VALUES(?,'elm','색','[]','','',?)",
            (int(grandchild[2:]), now)))
        self.assertNotEqual(self.c.view_signals(ident), after)

    def test_lateness_changes_the_signal_without_a_write(self):
        self.c.state()
        branch = self.below("H-1", "합성 늦음")
        self.c.say(branch, "답을 기다리는 합성 말", cards=[])
        ident = [int(branch[2:])]
        self.c.show(branch)
        before = self.c.view_signals(ident)
        real = self.s.clock
        self.s.clock = lambda: real() + 3600 * 24
        try:
            self.assertNotEqual(self.c.view_signals(ident), before)
            self.assertTrue(self.c.show(branch)["messages"][-1]["late"])
            self.assertEqual(self.c.view_signals(ident), self.c.view_signals(ident))
        finally:
            self.s.clock = real


if __name__ == "__main__":
    unittest.main()
