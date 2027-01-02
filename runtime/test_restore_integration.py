"""Restores of records that use what the screen line added: work put into a branch under a work contract,
a hidden assistant and files sent beside it. The head that vouches for a restore is the one a pull kept outside
the repository. All words, names and keys are made up."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import backup_files
from backup_files import Failed
from chat import Chats
from hooks import EVENT, Hooks, RETRY
import pull_backups
from store import Refused, Store
from test_exercise_and_trust import secret, tree
from test_placed_contracts import PlacedCase
from test_review_repros import LocalRemote
from test_store import HOUR, START


@unittest.skipUnless(shutil.which("age") and shutil.which("age-keygen"), "age is not installed")
class RestoredBranchWork(PlacedCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.data, self.repo, self.mirror = self.root / "data", self.root / "repo", self.root / "mirror"
        for d in (self.root, self.data, self.repo, self.mirror, self.root / "checkpoint"):
            d.mkdir(mode=0o700, exist_ok=True)
            os.chmod(d, 0o700)
        self.journal, self.checkpoint = self.root / "file-journal", self.root / "checkpoint" / "file-checkpoint"
        self.pin = self.root / "head-pin.json"
        self.key, self.recipients = self.root / "synth.key", self.root / "synth.pub"
        subprocess.run(["age-keygen", "-o", str(self.key)], check=True, capture_output=True)
        public = subprocess.run(["age-keygen", "-y", str(self.key)], check=True, capture_output=True, text=True).stdout
        self.recipients.write_text(public)
        os.chmod(self.recipients, 0o600)
        self.now, self.names, self.sent, self.answers = START, {"elm", "lark"}, [], []
        self.open_data(self.data)
        self.above = self.c.start("elm", "살림 이야기", title="살림")["id"]
        self.c.reply("elm", self.above, [self.c.read(self.above)["waiting"][-1]["id"]], "네", "noted")
        self.word = self.ask(self.above, "가계부를 따로 정리해 줘")
        self.there = self.branch(self.word, "가계부")

    def open_data(self, data, journal=None, checkpoint=None):
        """A server started on these records. A journal other than the one in use takes the same key."""
        self.s = Store(data / "handoff.sqlite3", lambda: self.names, lambda: self.now)
        self.c = Chats(self.s, lambda who: f"reg-{who}", journal=journal or self.journal, journal_key=self.journal / "key" if journal else None,
                       checkpoint=checkpoint or self.checkpoint)
        self.c.tidy()
        self.home = {c["who"]: c["id"] for c in self.c.state()["chats"]}
        self.h = Hooks(self.s, "https://galpi.example", self.post)

    def post(self, url, body, headers):
        message = json.loads(body)
        if message.get("type") == "verification":
            return 200, json.dumps({"challenge": message["challenge"]}).encode()
        self.sent.append(message)
        return (self.answers.pop(0) if self.answers else 200), b""

    def subscribe(self):
        self.h.answer("elm", {"id": 1, "method": "events/subscribe", "params": {
            "name": EVENT, "delivery": {"mode": "webhook", "url": "https://elm.invalid/hook", "secret": secret(7)}}})

    def told(self):
        """What a look at the outbox sends now."""
        self.sent.clear()
        self.h.deliver()
        return [m["data"] for m in self.sent]

    def reads(self, who, ref):
        try:
            return self.c.attachment(who, ref, 0, f"reg-{who}")[1]
        except Refused:
            return None

    def attach(self, name, payload):
        chat = self.home["elm"]
        held = self.c.reserve(chat, name, len(payload))
        self.c.part_path(held["stored"]).write_bytes(payload)
        staged = self.c.stage(held)
        self.c.say(chat, name, files=[staged["id"]])
        return staged["id"]

    def lived_in(self):
        """Branch work under a contract, files with a share, a hidden assistant and a watch; copied, pulled, and then changed."""
        self.subscribe()
        self.link = self.h.link("elm").removeprefix("https://galpi.example/new/")
        self.task = self.take("delivery")
        self.s.ack("elm", self.task, 1, self.at(5))
        self.kept, self.gone, self.extra = (self.attach(n, f"{n} words".encode()) for n in ("kept.txt", "gone.txt", "extra.txt"))
        self.c.share(self.kept, "lark", True)
        self.c.hide("elm", True)
        self.s.start_watch("elm", "끊긴 사이 끝나는 추적", "made-up", "cond", 30, self.at(1), allowed_gap_minutes=60)
        self.number = self.h.number(self.link)
        backup_files.backup(self.data, self.repo, recipient_file=self.recipients, journal=self.journal, checkpoint=self.checkpoint)
        self.assertEqual(pull_backups.pull(LocalRemote(self.repo), self.mirror, head_pin=self.pin)["errors"], [])
        self.c.share(self.kept, "lark", False)
        self.c.delete(self.gone)
        self.ask(self.home["elm"], "복사 뒤에 한 말")
        self.seen_later = self.h.number(self.link)
        self.assertGreater(self.seen_later, self.number)

    def restore(self, into, **said):
        said.setdefault("journal", self.journal)
        said.setdefault("checkpoint", self.checkpoint)
        said.setdefault("head_pin", self.pin)
        return backup_files.restore(said.pop("repo", self.mirror), into, said.pop("identity", self.key), now=self.now, **said)

    def in_use(self):
        return tree(self.journal, self.checkpoint.parent)

    def screen_is_as_it_was(self):
        self.assertEqual(self.c.state()["hidden"], ["elm"])
        self.assertEqual(self.chat_of(self.task), self.there)
        self.assertEqual(self.c.about(self.task)["work_contract"]["sources"], [self.word])

    def test_an_exercise_runs_the_screen_without_touching_the_journal_in_use_or_waking_anyone(self):
        self.lived_in()
        before = self.in_use()
        restored, apart = self.root / "restored", self.root / "exercise"
        out = self.restore(restored, exercise_journal=apart)
        self.assertEqual((out["purpose"], out["snapshot_note"]), ("exercise", "the newest known"))
        self.assertFalse((apart / "file-journal" / "key").exists())
        with self.assertRaisesRegex(Failed, "exercise"):
            backup_files.confirm(restored, now=self.now)

        self.now = START + 2 * HOUR
        self.open_data(restored, apart / "file-journal", apart / "checkpoint" / "file-checkpoint")
        self.assertTrue(self.c.sync())
        self.screen_is_as_it_was()
        self.assertEqual([self.reads(*x) for x in (("elm", self.kept), ("lark", self.kept), ("elm", self.gone))], ["kept.txt words", None, None])
        tasks = len(self.table("tasks"))
        self.s.settle()
        self.assertEqual((self.told(), len(self.table("tasks")), self.h.number(self.link)), ([], tasks, self.number))
        self.c.delete(self.kept)  # ends here only
        with self.assertRaisesRegex(Failed, "exercise"):
            backup_files.backup(restored, self.root / "repo-of-exercise", recipient_file=self.recipients, journal=apart / "file-journal",
                                checkpoint=apart / "checkpoint" / "file-checkpoint")

        self.open_data(restored)  # started on the journal in use by mistake: files stay shut and nothing is written there
        self.assertFalse(self.c.sync())
        self.assertEqual(self.in_use(), before)

        self.open_data(self.data, apart / "file-journal", apart / "checkpoint" / "file-checkpoint")
        self.assertFalse(self.c.sync())  # nor do the records in use take the copy
        self.open_data(self.data)
        self.assertTrue(self.c.sync())
        self.assertEqual(self.reads("elm", self.kept), "kept.txt words")

    def test_a_real_recovery_keeps_gates_contract_placement_hiding_and_what_was_taken_back(self):
        self.lived_in()
        restored = self.root / "restored"
        self.now = START + 2 * HOUR

        # the outside pin and the repository's own head are each needed
        with self.assertRaisesRegex(Failed, "kept outside"):
            self.restore(restored, head_pin=None, real_recovery=True)
        headless = self.root / "headless"
        shutil.copytree(self.mirror, headless)
        (headless / "head.json").unlink()
        with self.assertRaisesRegex(Failed, "no head.json"):
            self.restore(restored, repo=headless, real_recovery=True)
        other = self.root / "other.key"
        subprocess.run(["age-keygen", "-o", str(other)], check=True, capture_output=True)
        wrong = other.read_text().split()[-1]
        self.assertTrue(wrong.startswith("AGE-SECRET-KEY"))
        with self.assertRaises(Failed) as refused:
            self.restore(restored, identity=None, identity_text=wrong, real_recovery=True)
        self.assertNotIn("AGE-SECRET-KEY", str(refused.exception))
        self.assertFalse(restored.exists())

        out = self.restore(restored, real_recovery=True)
        self.assertEqual((out["purpose"], out["files_quarantined"]), ("recovery", False))

        # before confirmation both ways of telling stay shut, and nothing is settled
        self.open_data(restored)
        tasks = len(self.table("tasks"))
        self.s.settle()
        self.assertEqual((self.told(), len(self.table("tasks")), self.h.number(self.link)), ([], tasks, self.number))

        self.assertEqual(backup_files.confirm(restored, now=self.now)["held_webhooks"], 1)
        self.assertEqual(len(self.table("tasks")), tasks + 1)  # the watch that ran out while away left its report
        self.open_data(restored)
        self.assertEqual(self.told(), [])  # the subscription in the copy waits until it is made again
        self.assertEqual(self.h.number(self.link), self.now * 1000 + self.number + 1)  # none that was seen before
        self.assertNotEqual(self.h.number(self.link), self.seen_later)

        self.subscribe()
        self.answers = [503]  # hiding changes where it is listed, not what it is told
        self.assertEqual(len(self.told()), 1)
        first = self.sent[0]["eventId"]
        self.assertEqual(self.told(), [])
        self.now += RETRY[0]
        self.assertEqual(len(self.told()), 1)
        self.assertEqual(self.sent[0]["eventId"], first)
        self.assertEqual(self.told(), [])

        self.screen_is_as_it_was()
        report = next(t for t in self.s.inbox("elm")["to_receive"] if t["id"] != self.task)
        self.assertIn("추적 종료 보고", report["title"])
        self.assertEqual([self.reads(*x) for x in (("elm", self.kept), ("lark", self.kept), ("elm", self.gone))], ["kept.txt words", None, None])
        with self.assertRaises(Refused):
            self.c.original(self.gone)

        # the time promised for later was not swallowed by the restore
        self.now = START + 6 * HOUR
        self.assertIn({"reason": "due", "ref": self.task}, self.told())

        # the contract made before the copy still binds, and the result is told in the branch
        with self.assertRaises(Refused):  # a result that does not fit what was taken on
            self.report(self.task, self.statement(self.task, "delivery") | dict(scope="external"))
        done = self.report(self.task, self.statement(self.task, "delivery"))
        self.assertEqual(done["task"]["result"], "completed")
        self.assertEqual(self.c.show(self.there)["messages"][-1]["id"], done["message"])

    def test_quarantined_records_reach_the_journal_in_use_only_as_the_plan_said(self):
        self.lived_in()
        restored = self.root / "restored"
        self.now = START + 2 * HOUR
        self.restore(restored, journal=None, checkpoint=None, journal_copy=True, quarantine_files=True, journal_key=self.journal / "key",
                     real_recovery=True)
        before = self.in_use()
        self.open_data(restored)
        self.screen_is_as_it_was()
        self.assertFalse(self.c.sync())
        self.assertEqual([self.reads("elm", self.kept), self.reads("elm", self.gone)], [None, None])
        originals = lambda: [p for p in (restored / "files" / "objects").rglob("*") if p.is_file()]
        self.assertEqual(originals(), [])

        said = dict(journal=self.journal, checkpoint=self.checkpoint, head_pin=self.pin, repo=self.mirror, identity=self.key)
        with self.assertRaisesRegex(Failed, "kept outside"):
            backup_files.verify_journal(restored, **said | dict(head_pin=None))
        seen = backup_files.verify_journal(restored, **said)
        self.assertEqual((seen["applied"], seen["journal_shares_to_end"], seen["journal_files_to_delete"], seen["files_left"]), (False, 2, 0, 2))
        with self.assertRaisesRegex(Failed, "--plan"):
            backup_files.verify_journal(restored, real_recovery=True, **said)
        with self.assertRaisesRegex(Refused, "삭제를 다 마치지 못했습니다"):
            self.c.delete(self.extra)  # noted here after the plan was read; the journal cannot be written yet
        with self.assertRaisesRegex(Failed, "changed since that plan"):
            backup_files.verify_journal(restored, real_recovery=True, plan=seen["plan"], **said)
        self.assertEqual(self.in_use(), before)

        seen = backup_files.verify_journal(restored, **said)
        self.assertEqual((seen["journal_shares_to_end"], seen["journal_files_to_delete"], seen["files_left"]), (2, 1, 1))
        self.assertEqual(self.in_use(), before)
        done = backup_files.verify_journal(restored, real_recovery=True, plan=seen["plan"], **said)
        self.assertEqual((done["applied"], done["files"], done["files_quarantined"]), (True, 1, False))
        self.open_data(restored)
        self.assertTrue(self.c.sync())
        self.screen_is_as_it_was()
        self.assertEqual(self.c.original(self.kept)["name"], "kept.txt")  # the user has it; every share was taken back
        self.assertEqual([self.reads("elm", self.kept), self.reads("lark", self.kept)], [None, None])
        for ref in (self.gone, self.extra):
            with self.assertRaises(Refused):
                self.c.original(ref)
        self.assertEqual(len(originals()), 1)

    def test_a_lost_checkpoint_shuts_the_files_and_is_signed_again_only_on_outside_evidence(self):
        self.lived_in()
        self.checkpoint.unlink()
        self.open_data(self.data)
        self.assertFalse(self.c.sync())
        self.screen_is_as_it_was()
        with self.assertRaisesRegex(Failed, "checkpoint is missing"):
            backup_files.backup(self.data, self.repo, recipient_file=self.recipients, journal=self.journal, checkpoint=self.checkpoint)
        with self.assertRaisesRegex(Failed, "kept outside"):
            backup_files.recover_checkpoint(self.data, self.journal, self.checkpoint, apply=True)
        self.assertFalse(backup_files.recover_checkpoint(self.data, self.journal, self.checkpoint, head_pin=self.pin)["applied"])
        self.assertFalse(self.checkpoint.exists())
        self.assertTrue(backup_files.recover_checkpoint(self.data, self.journal, self.checkpoint, head_pin=self.pin, apply=True)["applied"])
        self.open_data(self.data)
        self.assertTrue(self.c.sync())
        self.assertEqual([self.reads("elm", self.kept), self.reads("elm", self.gone)], ["kept.txt words", None])


if __name__ == "__main__":
    unittest.main()
