"""A pinned branch: shortcut semantics, archive/reopen preservation without new Pin-only
assistant archive blockers, schema migration, older-version compatibility, and real
encrypted backup/restore preservation. All names and records are synthetic."""

from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import unittest

import backup_files
from chat import Chats
import recovery_fixture
from store import Store, USER, Refused
from test_chat import ChatCase


class Pins(ChatCase):
    def setUp(self):
        super().setUp()
        self.branch = self.c.open("elm", "여행")["id"]

    def row(self, ref=None):
        ref = ref or self.branch
        return next(c for c in self.c.state()["chats"] if c["id"] == ref)

    def test_it_changes_nothing_but_the_pin(self):
        before = self.row()
        self.assertNotIn("pinned", before)
        for _ in range(2):  # again is the same
            self.c.pin(self.branch, True)
        self.assertEqual(self.row(), before | {"pinned": True})
        self.c.pin(self.branch, False)
        self.assertEqual(self.row(), before)

    def test_pin_is_preserved_across_user_completion_and_legacy_archive(self):
        self.c.pin(self.branch, True)

        # Pin adds no blocker, and the assistant cannot archive regardless of pin state.
        read = self.c.read(self.branch, me="elm")["archive"]
        self.assertEqual((read["ok"], read["blockers"]), (False, [{"why": "갈래 보관과 완료는 사용자만 할 수 있습니다."}]))
        self.refused("사용자만", self.c.change, "elm", self.branch, archived=True)
        done = self.c.set_completion(USER, self.branch, True, 0)
        self.assertTrue(self.row()["pinned"])
        self.c.set_completion(USER, self.branch, False, done["version"])
        self.c.change(USER, self.branch, archived=True)
        self.assertEqual((self.row()["archived"], self.row()["pinned"]), (True, True))

        # Reopening preserves Pin; user archive also preserves Pin; user can unpin while archived (reversible)
        self.c.change(USER, self.branch, archived=False)
        self.assertEqual((self.row()["archived"], self.row()["pinned"]), (False, True))
        self.c.change(USER, self.branch, archived=True)
        self.assertEqual((self.row()["archived"], self.row()["pinned"]), (True, True))
        self.c.pin(self.branch, False)
        self.assertEqual((self.row()["archived"], self.row().get("pinned")), (True, None))
        self.c.change(USER, self.branch, archived=False)
        self.assertEqual((self.row()["archived"], self.row().get("pinned")), (False, None))

        # Existing real archive guards (unanswered user words & open task) still block assistant archive
        self.c.pin(self.branch, True)
        self.c.say(self.branch, "아직 답하지 않은 합성 질문")
        self.assertFalse(self.c.read(self.branch, me="elm")["archive"]["ok"])
        with self.assertRaises(Refused):
            self.c.change("elm", self.branch, archived=True)

        m = self.c.read(self.branch)["waiting"][-1]["id"]
        soon = datetime.now(timezone.utc) + timedelta(hours=3)
        self.c.reply("elm", self.branch, [m], "맡을게요", "taking", "열린 작업", "합성 완료", soon)
        self.assertFalse(self.c.read(self.branch, me="elm")["archive"]["ok"])
        with self.assertRaises(Refused):
            self.c.change("elm", self.branch, archived=True)

    def test_the_base_conversation_has_no_pin(self):
        with self.assertRaisesRegex(Refused, "기본 대화"):
            self.c.pin(self.home["elm"], True)

    def test_pre_pin_database_migrates_and_older_code_reads_writes_without_data_loss(self):
        # Seed real synthetic messages and sibling order before simulating a pre-Pin database
        second = self.c.open("elm", "숙소")["id"]
        self.c.say(self.branch, "이전 버전 합성 메시지")
        m = self.c.read(self.branch)["waiting"][-1]["id"]
        self.c.reply("elm", self.branch, [m], "이전 버전 합성 답장", "answered")
        before_msgs = [x["text"] for x in self.c.show(self.branch)["messages"]]

        # Drop `pins` table to emulate an existing pre-Pin SQLite database
        with closing(self.s._connect()) as db:
            db.execute("DROP TABLE pins")
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertNotIn("pins", tables)

        # Opening on new code migrates cleanly with zero loss of existing chats/messages
        upgraded = Chats(Store(self.s.path, self.s.members, self.s.clock))
        self.assertEqual([x["text"] for x in upgraded.show(self.branch)["messages"]], before_msgs)
        self.assertIn(second, {c["id"] for c in upgraded.state()["chats"]})

        upgraded.pin(self.branch, True)
        self.assertTrue(next(c for c in upgraded.state()["chats"] if c["id"] == self.branch)["pinned"])

        # Simulate older code reading/writing chats & messages without knowing about `pins`
        branch_num = int(self.branch[2:])
        with closing(sqlite3.connect(self.s.path)) as old_db:
            old_db.row_factory = sqlite3.Row
            row = old_db.execute("SELECT id, title, archived_at FROM chats WHERE id=?", (branch_num,)).fetchone()
            self.assertEqual(row["title"], "여행")
            old_db.execute("UPDATE chats SET title=? WHERE id=?", ("여행-구버전수정", branch_num))
            old_db.commit()

        # Reopening on new code retains both the older-code edit AND the Pin state with no data loss
        reopened = Chats(Store(self.s.path, self.s.members, self.s.clock))
        after = next(c for c in reopened.state()["chats"] if c["id"] == self.branch)
        self.assertEqual((after["title"], after["pinned"]), ("여행-구버전수정", True))
        self.assertEqual([x["text"] for x in reopened.show(self.branch)["messages"]], before_msgs)

    @unittest.skipUnless(shutil.which("age") and shutil.which("age-keygen"), "age is not installed")
    def test_backup_and_restore_preserve_pins_without_data_loss(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data, repo, restored = root / "data", root / "repo", root / "restored"
            data.mkdir(mode=0o700)
            key, pub = root / "synth.key", root / "synth.pub"
            subprocess.run(["age-keygen", "-o", str(key)], check=True, capture_output=True)
            pub.write_text(subprocess.run(["age-keygen", "-y", str(key)], check=True, capture_output=True, text=True).stdout)
            pub.chmod(0o600)

            s = Store(data / "handoff.sqlite3", lambda: {"elm"})
            c = Chats(s)
            c.state()
            open_pin = c.open("elm", "유지갈래")["id"]
            arch_pin = c.open("elm", "보관핀갈래")["id"]
            plain = c.open("elm", "일반갈래")["id"]
            c.say(open_pin, "백업 전 합성 메시지")
            m = c.read(open_pin)["waiting"][-1]["id"]
            c.reply("elm", open_pin, [m], "백업 전 합성 답변", "answered")
            c.pin(open_pin, True)
            c.pin(arch_pin, True)
            c.change(USER, arch_pin, archived=True)

            backup_files.backup(
                data, repo, recipient_file=pub,
                journal=root / "file-journal", checkpoint=root / "file-checkpoint",
            )
            recovery_fixture.recover(
                repo, restored, identity=key,
                journal=root / "file-journal", checkpoint=root / "file-checkpoint",
            )

            restored_chats = Chats(Store(restored / "handoff.sqlite3", lambda: {"elm"}))
            by_id = {x["id"]: x for x in restored_chats.state()["chats"]}
            self.assertEqual((by_id[open_pin].get("pinned"), by_id[open_pin]["archived"]), (True, False))
            self.assertEqual((by_id[arch_pin].get("pinned"), by_id[arch_pin]["archived"]), (True, True))
            self.assertIsNone(by_id[plain].get("pinned"))
            self.assertEqual(
                [x["text"] for x in restored_chats.show(open_pin)["messages"]],
                ["백업 전 합성 메시지", "백업 전 합성 답변"],
            )


if __name__ == "__main__":
    unittest.main()
