"""End-to-end tests for the unified backup_files + backup_job + pull_backups + quarantine + Web enforcement pipeline.
Covers loss, interruption, fake/tamper, stale/rollback, age>=1.3, stdin keys, 30d retention, and synthetic restore check."""

import asyncio
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import httpx

from admin import hash_password, write_private
import backup_files
from backup_files import Failed, InterruptedBackup
import backup_job
from chat import Chats
import images
import pull_backups
from pull_backups import PullError
from recovery_fixture import confirm, recover, verify
from store import Refused, Store
from test_images import png as make_png
from web import Web


REPO_ROOT = Path(__file__).parent
PNG_1X1 = make_png(2, 2)


class LocalRemote:
    """Simulates read-only SSH Remote (ls + cat only) over a local directory."""

    def __init__(self, root):
        self.root = Path(root)

    def listing(self, rel=""):
        target = self.root / rel if rel else self.root
        if not target.is_dir():
            raise PullError("missing remote dir")
        return {p.name for p in target.iterdir()}

    def stream(self, rel, sink, limit):
        target = self.root / rel
        if not target.is_file():
            raise PullError(f"missing remote file: {rel}")
        raw = target.read_bytes()
        if len(raw) > limit:
            raise PullError("remote file exceeds the size limit")
        sink(raw)
        return len(raw)

    def read_bytes(self, rel, limit=4 << 20):
        buf = bytearray()
        self.stream(rel, buf.extend, limit)
        return bytes(buf)


@unittest.skipUnless(shutil.which("age") and shutil.which("age-keygen"), "age is not installed")
class UnifiedBackupOps(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        os.chmod(self.root, 0o700)
        self.data = self.root / "data"
        self.journal = self.root / "file-journal"
        self.cp_dir = self.root / "checkpoint"
        self.checkpoint = self.cp_dir / "file-checkpoint"
        self.repo = self.root / "repo"
        self.mirror = self.root / "mirror"
        self.head_pin = self.root / "mirror-head-pin.json"
        for d in (self.data, self.cp_dir, self.repo, self.mirror):
            d.mkdir(mode=0o700)
        self.key = self.root / "private.key"
        self.pub_file = self.root / "recipients.txt"
        subprocess.run(["age-keygen", "-o", str(self.key)], check=True, capture_output=True)
        self.pub = subprocess.run(["age-keygen", "-y", str(self.key)], check=True, capture_output=True, text=True).stdout.strip()
        self.pub_file.write_text(self.pub + "\n")
        os.chmod(self.pub_file, 0o600)
        self.now_as = {"elm": "reg-elm-1", "lark": "reg-lark-1"}
        self.store = Store(self.data / "handoff.sqlite3", lambda: {"elm", "lark"})
        self.chats = Chats(self.store, lambda who: self.now_as.get(who), journal=self.journal, checkpoint=self.checkpoint)
        self.chats.tidy()
        self.chat_id = {c["who"]: c["id"] for c in self.chats.state()["chats"]}["elm"]

    def _attach(self, name, payload):
        held = self.chats.reserve(self.chat_id, name, len(payload))
        self.chats.part_path(held["stored"]).write_bytes(payload)
        staged = self.chats.stage(held)
        self.chats.say(self.chat_id, f"send {name}", files=[staged["id"]])
        return staged["id"]

    def test_age_version_gate_and_secret_rejection_and_stdin_keys(self):
        # Reject old age < 1.3
        old_age = self.root / "fake-age-121"
        old_age.write_text("#!/bin/sh\necho v1.2.1\n")
        old_age.chmod(0o700)
        with self.assertRaisesRegex(Failed, "too old|1.3"):
            backup_files.resolve_age_bin(old_age)

        # Reject private key passed as recipient or inside recipient file
        secret_text = self.key.read_text()
        with self.assertRaisesRegex(Failed, "private key") as ctx:
            backup_files.backup(self.data, self.repo, recipient=secret_text, journal=self.journal, checkpoint=self.checkpoint)
        self.assertNotIn("AGE-SECRET-KEY", str(ctx.exception))
        bad_pub = self.root / "bad-pub.txt"
        bad_pub.write_text(secret_text)
        with self.assertRaisesRegex(Failed, "private key"):
            backup_files.backup(self.data, self.repo, recipient_file=bad_pub, journal=self.journal, checkpoint=self.checkpoint)

        # Checkpoint inside data or repo MUST be refused
        with self.assertRaisesRegex(Failed, "outside data"):
            backup_files.backup(self.data, self.repo, recipient_file=self.pub_file, journal=self.journal, checkpoint=self.data / "cp")
        with self.assertRaisesRegex(Failed, "outside backup repository"):
            backup_files.backup(self.data, self.repo, recipient_file=self.pub_file, journal=self.journal, checkpoint=self.repo / "cp")

        # Stdin identity & journal key restore (no private key path passed)
        self._attach("note.txt", b"hello-stdin")
        backup_files.backup(self.data, self.repo, recipient_file=self.pub_file, journal=self.journal, checkpoint=self.checkpoint)
        key_line = next(line.strip() for line in self.key.read_text().splitlines() if line.startswith("AGE-SECRET-KEY-"))
        jkey_hex = (self.journal / "key").read_text().strip()
        into = self.root / "restored-stdin"
        out = recover(
            self.repo,
            into,
            identity_text=key_line,
            journal=self.journal,
            journal_key_text=jkey_hex,
            checkpoint=self.checkpoint,
        )
        self.assertEqual((out["files"], out["files_quarantined"]), (1, False))
        self.assertFalse((into / "file-journal").exists())

    def test_backup_job_readonly_data_permissions_lock_stale_sweep_retention_and_interrupt(self):
        f1 = self._attach("first.txt", b"first-payload")
        # Refuse non-0700 repo
        self.repo.chmod(0o755)
        with self.assertRaisesRegex(Failed, "0700"):
            backup_job.run_job(self.data, self.repo, self.pub_file, journal=self.journal, checkpoint=self.checkpoint)
        self.repo.chmod(0o700)

        # Stale stage dir (>600s) is swept; fresh stage dir is kept
        stale = self.repo / f"{backup_files.STAGE_PREFIX}old"
        fresh = self.repo / f"{backup_files.STAGE_PREFIX}new"
        stale.mkdir(mode=0o700)
        fresh.mkdir(mode=0o700)
        os.utime(stale, (1000, 1000))

        # Active flock -> BlockingIOError (EX_TEMPFAIL=75 in CLI)
        lock_fd = os.open(self.repo / backup_job.LOCK_NAME, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(BlockingIOError):
                backup_job.run_job(self.data, self.repo, self.pub_file, journal=self.journal, checkpoint=self.checkpoint)
        finally:
            os.close(lock_fd)

        # Run day 1 backup; verify data/ has no temp/stage files created (SQLite WAL -shm/-wal lock files excluded)
        day = 86400
        start = 1_800_000_000
        os.utime(fresh, (start - 10, start - 10))
        data_before = sorted(p.name for p in self.data.iterdir() if not p.name.endswith(("-wal", "-shm")))
        with mock.patch.object(backup_files.time, "time", lambda: start):
            rep1 = backup_job.run_job(self.data, self.repo, self.pub_file, journal=self.journal, checkpoint=self.checkpoint, keep_days=30, now=start)
        self.assertEqual((rep1["swept"], rep1["backup"]["files"], stale.exists(), fresh.exists()), (1, 1, False, True))
        self.assertEqual(sorted(p.name for p in self.data.iterdir() if not p.name.endswith(("-wal", "-shm"))), data_before)

        # Delete f1, add f2, run day 35 -> 30d retention prunes day 1 snapshot & f1 object!
        self.chats.delete(f1)
        self._attach("second.txt", b"second-payload")
        with mock.patch.object(backup_files.time, "time", lambda: start + 35 * day):
            rep2 = backup_job.run_job(self.data, self.repo, self.pub_file, journal=self.journal, checkpoint=self.checkpoint, keep_days=30, now=start + 35 * day)
        self.assertEqual((rep2["prune"]["snapshots_kept"], rep2["prune"]["snapshots_removed"], rep2["prune"]["originals_removed"]), (1, 1, 1))

        # Simulated SIGTERM mid-backup leaves ZERO stage dirs and ZERO partial snapshots
        def interrupt_seal(*args, **kwargs):
            raise InterruptedBackup(signal.SIGTERM)

        with mock.patch.object(backup_files, "_seal", interrupt_seal):
            with self.assertRaises(InterruptedBackup):
                backup_job.run_job(self.data, self.repo, self.pub_file, journal=self.journal, checkpoint=self.checkpoint)
        self.assertEqual([p for p in (self.repo / "snapshots").iterdir() if p.name.startswith(".")], [])
        self.assertEqual([p for p in self.repo.iterdir() if p.name.startswith(backup_files.STAGE_PREFIX) and p.name != fresh.name], [])

    def test_pull_backups_incremental_tamper_loss_and_anti_rollback_pin(self):
        self._attach("a.bin", b"A" * 4096)
        day = 86400
        t0 = 1_800_000_000
        with mock.patch.object(backup_files.time, "time", lambda: t0):
            backup_job.run_job(self.data, self.repo, self.pub_file, journal=self.journal, checkpoint=self.checkpoint, keep_days=30, now=t0)

        # First pull fetches 1 snapshot + 1 object
        res1 = pull_backups.pull(LocalRemote(self.repo), self.mirror, head_pin=self.head_pin)
        self.assertEqual((len(res1["snapshots_fetched"]), res1["objects_fetched"], res1["errors"]), (1, 1, []))
        self.assertTrue(self.head_pin.is_file())
        snap1 = res1["snapshots_fetched"][0]

        # Second backup adds 1 new file; second pull fetches ONLY 1 new object + 1 new snapshot
        self._attach("b.bin", b"B" * 4096)
        with mock.patch.object(backup_files.time, "time", lambda: t0 + day):
            backup_job.run_job(self.data, self.repo, self.pub_file, journal=self.journal, checkpoint=self.checkpoint, keep_days=30, now=t0 + day)
        res2 = pull_backups.pull(LocalRemote(self.repo), self.mirror, head_pin=self.head_pin)
        self.assertEqual((len(res2["snapshots_fetched"]), len(res2["snapshots_present"]), res2["objects_fetched"], res2["errors"]), (1, 1, 1, []))

        # Even if server prunes snap1 after 35 days, Mac mirror NEVER deletes snap1!
        with mock.patch.object(backup_files.time, "time", lambda: t0 + 35 * day):
            backup_job.run_job(self.data, self.repo, self.pub_file, journal=self.journal, checkpoint=self.checkpoint, keep_days=30, now=t0 + 35 * day)
        res3 = pull_backups.pull(LocalRemote(self.repo), self.mirror, head_pin=self.head_pin)
        self.assertEqual(res3["errors"], [])
        self.assertTrue((self.mirror / "snapshots" / snap1).is_dir())

        # Anti-rollback: if remote rolls back head.json to snap1, pull REFUSES and preserves Mac's mirror + head_pin!
        pin_before = self.head_pin.read_bytes()
        fake_old = json.loads((self.repo / "head.json").read_text())
        old_body = json.loads(fake_old["body"])
        old_body["snapshot"] = snap1
        old_body["head"]["n"] = 1
        fake_old["body"] = json.dumps(old_body, separators=(",", ":"), sort_keys=True)
        rollback_repo = self.root / "rollback-repo"
        shutil.copytree(self.repo, rollback_repo)
        (rollback_repo / "head.json").write_text(json.dumps(fake_old))
        with self.assertRaisesRegex(PullError, "rolled back"):
            pull_backups.pull(LocalRemote(rollback_repo), self.mirror, head_pin=self.head_pin)
        self.assertEqual(self.head_pin.read_bytes(), pin_before)

        # Foreign journal identity on remote -> REFUSED!
        foreign_repo = self.root / "foreign-repo"
        shutil.copytree(self.repo, foreign_repo)
        fdoc = json.loads((foreign_repo / "head.json").read_text())
        fbody = json.loads(fdoc["body"])
        fbody["head"]["ident"] = "f" * 32
        fdoc["body"] = json.dumps(fbody, separators=(",", ":"), sort_keys=True)
        (foreign_repo / "head.json").write_text(json.dumps(fdoc))
        with self.assertRaisesRegex(PullError, "identity changed"):
            pull_backups.pull(LocalRemote(foreign_repo), self.mirror, head_pin=self.head_pin)

        # Tampered object on remote -> rejected during pull of new snapshot!
        self._attach("c.bin", b"C" * 4096)
        with mock.patch.object(backup_files.time, "time", lambda: t0 + 36 * day):
            backup_job.run_job(self.data, self.repo, self.pub_file, journal=self.journal, checkpoint=self.checkpoint, keep_days=30, now=t0 + 36 * day)
        latest_snap = sorted((self.repo / "snapshots").iterdir())[-1].name
        idx = json.loads(json.loads((self.repo / "snapshots" / latest_snap / "index").read_text())["body"])
        newest_obj = [o for o in idx["objects"] if not (self.mirror / "objects" / o).exists()][0]
        tamper_repo = self.root / "tamper-repo"
        shutil.copytree(self.repo, tamper_repo)
        (tamper_repo / "objects" / newest_obj).write_bytes(b"not-an-age-file")
        with self.assertRaisesRegex(PullError, "head pin not advanced|verification failed"):
            pull_backups.pull(LocalRemote(tamper_repo), self.mirror, head_pin=self.head_pin)
        self.assertFalse((self.mirror / "objects" / newest_obj).exists())

        # Restore from clean mirror with independent checkpoint + Mac head_pin succeeds!
        pull_backups.pull(LocalRemote(self.repo), self.mirror, head_pin=self.head_pin)
        restored = self.root / "from-mirror"
        out = recover(
            self.mirror, restored, self.key, journal=self.journal, checkpoint=self.checkpoint, head_pin=self.head_pin
        )
        self.assertEqual((out["files"], out["files_quarantined"]), (3, False))

    def test_quarantined_journal_copy_blocks_web_preview_download_share_until_verified(self):
        # Attach a picture (with preview/thumb capability) and a text file
        f_pic = self._attach("pic.png", PNG_1X1)
        f_del = self._attach("will-delete.txt", b"must-not-revive-after-backup")
        backup_files.backup(self.data, self.repo, recipient_file=self.pub_file, journal=self.journal, checkpoint=self.checkpoint)

        # User DELETES f_del AFTER the backup! (journal.age in repo does NOT know about this deletion!)
        self.chats.delete(f_del)

        # Restore with --journal-copy --quarantine-files (simulating unverified journal copy)
        q_dir = self.root / "quarantined"
        out = recover(
            self.repo,
            q_dir,
            self.key,
            journal_copy=True,
            quarantine_files=True,
            journal_key=self.journal / "key",
        )
        self.assertEqual((out["files_quarantined"], out["unpacked"]), (True, 0))
        write_private(q_dir / "web-password", hash_password("pw"))

        # Even after confirming notifications, files remain strictly quarantined!
        confirm(q_dir)
        self.assertTrue(backup_files.status(q_dir)["files_quarantined"])

        r_store = Store(q_dir / "handoff.sqlite3", lambda: {"elm", "lark"})
        r_chats = Chats(r_store, lambda who: self.now_as.get(who), journal=self.journal, checkpoint=self.checkpoint)
        r_chats.tidy()
        self.assertFalse(r_chats.trusted)
        web = Web(r_store, q_dir / "web-password", chats=r_chats)

        async def check_web(app, expect_pic_status, expect_del_status, expect_share_status):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://galpi.example") as client:
                r = await client.post("/login", data={"password": "pw"})
                self.assertEqual(r.status_code, 303)
                # Real plural /files/{ref}, /files/{ref}/preview, /files/{ref}/thumb routes!
                self.assertEqual((await client.get(f"/files/{f_pic}")).status_code, expect_pic_status)
                self.assertEqual((await client.get(f"/files/{f_pic}/preview")).status_code, expect_pic_status)
                self.assertEqual((await client.get(f"/files/{f_pic}/thumb")).status_code, 404)  # thumbs are excluded from backups
                self.assertEqual((await client.get(f"/files/{f_del}")).status_code, expect_del_status)
                share = await client.post(
                    f"/api/share/{f_pic}",
                    json={"who": "lark", "on": True},
                    headers={"origin": "https://galpi.example"},
                )
                self.assertEqual(share.status_code, expect_share_status)
                if expect_pic_status == 404:
                    shown = (await client.get(f"/api/chats/{self.chat_id}")).json()
                    files_seen = [f for m in shown["messages"] for f in m.get("files", [])]
                    self.assertTrue(all(f.get("locked") and f.get("quarantined") and "name" not in f for f in files_seen))

        asyncio.run(check_web(web, 404, 404, 409))

        # Fake/stale journal fails verify_journal closed!
        stale_j = self.root / "stale-journal"
        stale_j.mkdir(mode=0o700)
        shutil.copy(self.journal / "key", stale_j / "key")
        (stale_j / "events").write_bytes((self.journal / "events").read_bytes().rsplit(b"\n", 2)[0] + b"\n")
        with self.assertRaises(Failed):
            verify(q_dir, stale_j, self.checkpoint, repo=self.repo, identity=self.key)
        self.assertTrue(backup_files.status(q_dir)["files_quarantined"])

        # Now verify with the TRUSTED current live journal + independent signed checkpoint:
        # f_del is permanently tombstoned (never revived!), only f_pic is unpacked and verified!
        v_out = verify(q_dir, self.journal, self.checkpoint, repo=self.repo, identity=self.key)
        self.assertEqual((v_out["files"], v_out["files_quarantined"]), (1, False))
        self.assertFalse(backup_files.status(q_dir)["files_quarantined"])
        r_store2 = Store(q_dir / "handoff.sqlite3", lambda: {"elm", "lark"})
        r_chats2 = Chats(r_store2, lambda who: self.now_as.get(who), journal=self.journal, checkpoint=self.checkpoint)
        self.assertTrue(r_chats2.sync())
        with self.assertRaises(Refused):
            r_chats2.original(f_del)
        self.assertEqual(r_chats2.original(f_pic)["name"], "pic.png")
        web2 = Web(r_store2, q_dir / "web-password", chats=r_chats2)
        asyncio.run(check_web(web2, 200, 404, 200))


    def test_cli_subcommands_backup_job_status_confirm_and_fail_closed_journal_copy(self):
        self._attach("cli.txt", b"cli-body")
        job = subprocess.run(
            [
                sys.executable, str(REPO_ROOT / "backup_job.py"),
                "--data", str(self.data), "--repo", str(self.repo), "--recipient-file", str(self.pub_file),
                "--journal", str(self.journal), "--checkpoint", str(self.checkpoint), "--keep-days", "30",
            ],
            capture_output=True, text=True,
        )
        self.assertEqual(job.returncode, 0, job.stderr)
        self.assertEqual(json.loads(job.stdout)["backup"]["files"], 1)

        # CLI --journal-copy alone fails closed (exit 1)
        bad = subprocess.run(
            [
                sys.executable, str(REPO_ROOT / "backup_files.py"), "restore",
                "--repo", str(self.repo), "--identity", str(self.key), "--into", str(self.root / "bad-into"),
                "--journal-copy", "--journal-key", str(self.journal / "key"),
            ],
            capture_output=True, text=True,
        )
        self.assertEqual(bad.returncode, 1)
        self.assertFalse((self.root / "bad-into").exists())

        # CLI restore with stdin --identity - + status + confirm
        key_line = next(line.strip() for line in self.key.read_text().splitlines() if line.startswith("AGE-SECRET-KEY-"))
        into = self.root / "cli-restored"
        res = subprocess.run(
            [
                sys.executable, str(REPO_ROOT / "backup_files.py"), "restore",
                "--repo", str(self.repo), "--identity", "-", "--into", str(into),
                "--journal", str(self.journal), "--checkpoint", str(self.checkpoint),
                "--expect-head", json.loads(job.stdout)["backup"]["expect_head"], "--real-recovery",
            ],
            input=key_line + "\n", capture_output=True, text=True,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        st1 = subprocess.run([sys.executable, str(REPO_ROOT / "backup_files.py"), "status", "--data", str(into)], capture_output=True, text=True)
        self.assertEqual((st1.returncode, json.loads(st1.stdout)["state"]), (0, "awaiting confirmation"))
        cf1 = subprocess.run([sys.executable, str(REPO_ROOT / "backup_files.py"), "confirm", "--data", str(into)], capture_output=True, text=True)
        self.assertEqual((cf1.returncode, json.loads(cf1.stdout)["already_confirmed"]), (0, False))
        cf2 = subprocess.run([sys.executable, str(REPO_ROOT / "backup_files.py"), "confirm", "--data", str(into)], capture_output=True, text=True)
        self.assertEqual((cf2.returncode, json.loads(cf2.stdout)["already_confirmed"]), (0, True))

    def test_cli_restore_refuses_spoiled_or_swapped_keys_without_echoing_them(self):
        self._attach("keys.txt", b"keys-body")
        backup_files.backup(self.data, self.repo, recipient_file=self.pub_file, journal=self.journal, checkpoint=self.checkpoint)
        key_line = next(line.strip() for line in self.key.read_text().splitlines() if line.startswith("AGE-SECRET-KEY-"))
        jkey_hex = (self.journal / "key").read_text().strip()
        identity_file, journal_file = str(self.key), str(self.journal / "key")

        def restore(number, identity, journal_key, typed):
            into = self.root / f"keys-{number}"
            run = subprocess.run(
                [
                    sys.executable, str(REPO_ROOT / "backup_files.py"), "restore",
                    "--repo", str(self.repo), "--identity", identity, "--into", str(into),
                    "--journal-copy", "--journal-key", journal_key, "--quarantine-files", "--without-head-pin",
                ],
                input=typed + "\n", capture_output=True, text=True,
            )
            for secret in (key_line[:-3], "AGE-SECRET-KEY", jkey_hex[:-1]):
                self.assertNotIn(secret, run.stdout + run.stderr)
            return run, into

        for number, given in enumerate((("-", journal_file, key_line), (identity_file, "-", jkey_hex))):
            run, into = restore(number, *given)
            self.assertEqual((run.returncode, into.exists()), (0, True), run.stderr)
        refused = (("-", journal_file, key_line[:-3] + "'("), ("-", journal_file, jkey_hex),
                   (identity_file, "-", jkey_hex[:-1]), (identity_file, "-", key_line))
        for number, given in enumerate(refused, 2):
            with self.subTest(number):
                run, into = restore(number, *given)
                self.assertEqual((run.returncode, into.exists()), (1, False), run.stderr)


if __name__ == "__main__":
    unittest.main()
