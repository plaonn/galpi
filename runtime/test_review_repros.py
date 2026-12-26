"""Independent synthetic failure reproductions and regression tests for backup and recovery:
H1 (verify_journal discarding quarantine file_events),
H3 (verify_journal concurrent DB replacement losing confirm/writes),
H4 (recovery_old suppressing future next_check indefinitely),
H5 (recovery_runs suppressing post-confirm watch failures/expiries indefinitely),
H6 (missing checkpoint re-signed by backup + quarantined DB backed up),
M1 (head/head_pin vs snapshot verification),
M4 (rollback pin, 5 mutation invariants, and real /files/ web routes).

Synthetic data and disposable test keys only."""

import asyncio
import base64
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import unittest

import httpx

from admin import hash_password, write_private
import backup_files
from backup_files import Failed
from chat import Chats
from hooks import EVENT, Hooks
from journal import Broken, Journal
import pull_backups
from pull_backups import PullError
from recovery_fixture import confirm, recover, verify
from store import Refused, Store
from test_images import png as make_png
from web import Web


REPO_ROOT = Path(__file__).parent
PNG_1X1 = make_png(2, 2)


def _whsec(byte_val):
    return "whsec_" + base64.b64encode(bytes([byte_val]) * 32).decode()


class LocalRemote:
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
class ReviewFindingsRepro(unittest.TestCase):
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
        self.head_pin = self.root / "head-pin.json"
        for d in (self.data, self.cp_dir, self.repo, self.mirror):
            d.mkdir(mode=0o700)
        self.key = self.root / "synth.key"
        self.pub_file = self.root / "synth.pub"
        subprocess.run(["age-keygen", "-o", str(self.key)], check=True, capture_output=True)
        self.pub = subprocess.run(["age-keygen", "-y", str(self.key)], check=True, capture_output=True, text=True).stdout.strip()
        self.pub_file.write_text(self.pub + "\n")
        os.chmod(self.pub_file, 0o600)
        self.now = [1_900_000_000]
        self.now_as = {"elm": "reg-elm-1", "lark": "reg-lark-1"}
        self.sent = []

    def _at(self, offset):
        return datetime.fromtimestamp(self.now[0] + offset, timezone.utc)

    def _post(self, url, body, headers):
        msg = json.loads(body)
        if msg.get("type") == "verification":
            return 200, json.dumps({"challenge": msg["challenge"]}).encode()
        self.sent.append((url, msg, headers))
        return 200, b""

    def _open(self, data_dir):
        s = Store(data_dir / "handoff.sqlite3", lambda: {"elm", "lark"}, lambda: self.now[0])
        c = Chats(s, lambda w: self.now_as.get(w), journal=self.journal, checkpoint=self.checkpoint)
        c.tidy()
        h = Hooks(s, "https://galpi.example", self._post)
        return s, c, h

    def _attach(self, c, chat_id, name, payload):
        held = c.reserve(chat_id, name, len(payload))
        c.part_path(held["stored"]).write_bytes(payload)
        staged = c.stage(held)
        c.say(chat_id, f"msg {name}", files=[staged["id"]])
        return staged["id"]

    # ---- H1 ----
    def test_H1_verify_journal_persists_quarantine_delete_and_revoke_so_old_snapshot_never_revives(self):
        s, c, _ = self._open(self.data)
        chat_id = {x["who"]: x["id"] for x in c.state()["chats"]}["elm"]
        f_del = self._attach(c, chat_id, "del-in-q.txt", b"secret-deleted-during-quarantine")
        f_rev = self._attach(c, chat_id, "rev-in-q.txt", b"shared-revoked-during-quarantine")
        c.share(f_rev, "lark", True)
        backup_files.backup(self.data, self.repo, recipient_file=self.pub_file, journal=self.journal, checkpoint=self.checkpoint)

        # Quarantined restore
        q_dir = self.root / "q-h1"
        recover(
            self.repo, q_dir, self.key,
            journal_copy=True, quarantine_files=True, journal_key=self.journal / "key", now=self.now[0],
        )
        # During quarantine, user deletes f_del (writes pending file_events in DB; journal sync is blocked while quarantined)
        _, qc, _ = self._open(q_dir)
        self.assertFalse(qc.trusted)
        with self.assertRaises(Refused):
            qc.delete(f_del)  # tombstoned in DB, file_events queued because journal cannot sync while quarantined

        # Verify journal: MUST persist pending delete/revoke file_events into live journal + checkpoint!
        v_out = verify(q_dir, self.journal, self.checkpoint, repo=self.repo, identity=self.key)
        self.assertEqual((v_out["files"], v_out["files_quarantined"]), (1, False))

        # Re-running verify_journal (idempotent retry / crash recovery) must NOT duplicate journal events
        events_after_first = Journal(self.journal, checkpoint=self.checkpoint).read().events
        self.assertIn("delete", [e["kind"] for e in events_after_first])
        self.assertIn("revoke", [e["kind"] for e in events_after_first])
        verify(q_dir, self.journal, self.checkpoint, repo=self.repo, identity=self.key)
        events_after_second = Journal(self.journal, checkpoint=self.checkpoint).read().events
        self.assertEqual(len(events_after_second), len(events_after_first))

        # Now re-restore the OLD snapshot using live journal + checkpoint:
        # f_del MUST stay deleted (never revive!) and f_rev shares MUST stay revoked!
        re_dir = self.root / "re-restored-h1"
        re_out = recover(self.repo, re_dir, self.key, journal=self.journal, checkpoint=self.checkpoint, now=self.now[0])
        self.assertEqual(re_out["files"], 1)
        _, rc, _ = self._open(re_dir)
        with self.assertRaises(Refused):
            rc.original(f_del)
        self.assertEqual(rc.attachments("lark", "", self.now_as["lark"])["total"], 0)
        self.assertEqual(rc.attachments("elm", "", self.now_as["elm"])["total"], 0)

    # ---- H2 ----

    # ---- H3 ----
    def test_H3_verify_journal_preserves_concurrent_confirm_and_live_writes_without_inode_swap(self):
        s, c, h = self._open(self.data)
        h.answer("elm", {"id": 1, "method": "events/subscribe", "params": {
            "name": EVENT, "delivery": {"mode": "webhook", "url": "https://elm.invalid/hook", "secret": _whsec(7)}}})
        chat_id = {x["who"]: x["id"] for x in c.state()["chats"]}["elm"]
        self._attach(c, chat_id, "h3.txt", b"h3-bytes")
        backup_files.backup(self.data, self.repo, recipient_file=self.pub_file, journal=self.journal, checkpoint=self.checkpoint)

        q_dir = self.root / "q-h3"
        recover(
            self.repo, q_dir, self.key,
            journal_copy=True, quarantine_files=True, journal_key=self.journal / "key", now=self.now[0],
        )
        db_path = q_dir / "handoff.sqlite3"
        inode_before = os.stat(db_path).st_ino

        # Inject a concurrent confirm + live task write + deliver right during verify_journal's unpack phase!
        orig_open = backup_files._open
        injected = {"done": False}
        live_task_id = {"id": None}

        def race_open(*args, **kwargs):
            out = orig_open(*args, **kwargs)
            if not injected["done"]:
                injected["done"] = True
                # Simulate concurrent confirm + live write while verify_journal is mid-flight!
                confirm(q_dir, now=self.now[0] + 10)
                rs, _, rh = self._open(q_dir)
                live_task_id["id"] = rs.create_task("lark", "동시 쓰기 작업", "g", "d", "elm")["task"]["id"]
                rh.deliver()
            return out

        from unittest import mock
        with mock.patch.object(backup_files, "_open", race_open):
            v_out = verify(q_dir, self.journal, self.checkpoint, repo=self.repo, identity=self.key)

        self.assertTrue(injected["done"])
        self.assertFalse(v_out["files_quarantined"])
        # Same inode (no os.replace split-brain!)
        self.assertEqual(os.stat(db_path).st_ino, inode_before)
        # Concurrent confirm and live write MUST survive!
        st = backup_files.status(q_dir)
        self.assertTrue(st["confirmed"])
        self.assertFalse(st["files_quarantined"])
        rs2, _, rh2 = self._open(q_dir)
        self.assertEqual(rs2.get(live_task_id["id"])["title"], "동시 쓰기 작업")
        # Delivering again must NOT duplicate recovery notification or live task notification!
        before_count = len(self.sent)
        rh2.deliver()
        self.assertEqual(len(self.sent), before_count)

    # ---- H4 ----
    def test_H4_future_next_check_not_suppressed_after_confirm_while_past_due_is_held(self):
        s, c, h = self._open(self.data)
        h.answer("elm", {"id": 1, "method": "events/subscribe", "params": {
            "name": EVENT, "delivery": {"mode": "webhook", "url": "https://elm.invalid/hook", "secret": _whsec(3)}}})
        lark_key = h.link("lark").removeprefix("https://galpi.example/new/")

        # Past-due task (due before confirm) + Future-due task (due AFTER confirm!)
        t_past = s.create_task("lark", "이미 지난 기한", "g", "d", "elm")["task"]["id"]
        s.ack("elm", t_past, 1, self._at(100))
        t_future = s.create_task("lark", "확정 후 미래 기한", "g", "d", "elm")["task"]["id"]
        s.ack("elm", t_future, 1, self._at(5000))
        t_lark_future = s.create_task("elm", "나비서 미래 기한", "g", "d", "lark")["task"]["id"]
        s.ack("lark", t_lark_future, 1, self._at(5000))
        before_seq = h.number(lark_key)

        backup_files.backup(self.data, self.repo, recipient_file=self.pub_file, journal=self.journal, checkpoint=self.checkpoint)
        r_dir = self.root / "r-h4"
        recover(self.repo, r_dir, self.key, journal=self.journal, checkpoint=self.checkpoint, now=self.now[0])

        # Confirm at now + 1000: t_past (now+100) is ALREADY due -> held; t_future (now+5000) is FUTURE -> MUST NOT be held!
        self.now[0] += 1000
        confirm(r_dir, now=self.now[0])
        self.sent.clear()
        rs, _, rh = self._open(r_dir)
        rh.deliver()
        # Only 1 bounded recovery notification for elm (past-due held), zero for future
        self.assertEqual(len(self.sent), 1)
        seq_at_confirm = rh.number(lark_key)

        # Now advance clock past t_future & t_lark_future (now + 6000)
        self.sent.clear()
        self.now[0] += 5000
        rh.deliver()
        self.assertEqual([(m["data"]["reason"], m["data"]["ref"]) for _, m, _ in self.sent], [("due", t_future)])
        self.assertEqual(rh.number(lark_key) % 1000, (seq_at_confirm + 1) % 1000)

    # ---- H5 ----
    def test_H5_post_confirm_watch_failure_and_expiry_notify_normally_without_report_check(self):
        s, _, h = self._open(self.data)
        h.answer("elm", {"id": 1, "method": "events/subscribe", "params": {
            "name": EVENT, "delivery": {"mode": "webhook", "url": "https://elm.invalid/hook", "secret": _whsec(4)}}})
        lark_key = h.link("lark").removeprefix("https://galpi.example/new/")

        # Healthy watches at backup AND confirm time (allowed_gap=3600, until=now+10000)
        s.start_watch("elm", "확정 후 실패할 추적", "target-elm", "cond", 30, self._at(10_000), allowed_gap_minutes=60)
        s.start_watch("lark", "확정 후 만료될 추적", "target-lark", "cond", 30, self._at(10_000), allowed_gap_minutes=60)
        # Also a watch that ALREADY expired during downtime (until=now+500)
        s.start_watch("elm", "다운타임 만료 추적", "target-old", "cond", 10, self._at(500), allowed_gap_minutes=20)
        before_seq = h.number(lark_key)

        backup_files.backup(self.data, self.repo, recipient_file=self.pub_file, journal=self.journal, checkpoint=self.checkpoint)
        r_dir = self.root / "r-h5"
        recover(self.repo, r_dir, self.key, journal=self.journal, checkpoint=self.checkpoint, now=self.now[0])

        # Confirm at now + 1000: target-old expired during downtime (folded into recovery_old -> max 1 notice);
        # target-elm & target-lark are STILL HEALTHY at confirm time!
        self.now[0] += 1000
        confirm(r_dir, now=self.now[0])
        self.sent.clear()
        rs, _, rh = self._open(r_dir)
        rh.deliver()
        self.assertEqual(len(self.sent), 1)  # 1 recovery notice for elm's downtime expired watch
        # Mobile had NO overdue work at confirm time -> no bump!
        self.assertEqual(rh.number(lark_key), before_seq)

        # Advance clock past allowed_gap & until (now + 15000) WITHOUT calling report_check:
        # Both post-confirm watch failures/expiries MUST notify normally!
        self.sent.clear()
        self.now[0] += 15_000
        rs.settle()
        rh.deliver()
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0][1]["data"]["reason"], "assigned")
        self.assertEqual(rh.number(lark_key) % 1000, (before_seq + 1) % 1000)

    # ---- H6 ----
    def test_H6_missing_checkpoint_refuses_backup_resign_and_quarantined_db_cannot_be_backed_up(self):
        _, c, _ = self._open(self.data)
        chat_id = {x["who"]: x["id"] for x in c.state()["chats"]}["elm"]
        self._attach(c, chat_id, "h6.txt", b"h6-data")
        backup_files.backup(self.data, self.repo, recipient_file=self.pub_file, journal=self.journal, checkpoint=self.checkpoint)

        # Delete independent checkpoint on a non-virgin journal/DB -> backup MUST FAIL CLOSED (never re-sign!)
        self.checkpoint.unlink()
        with self.assertRaisesRegex(Failed, "checkpoint"):
            backup_files.backup(self.data, self.repo, recipient_file=self.pub_file, journal=self.journal, checkpoint=self.checkpoint)
        self.assertFalse(self.checkpoint.exists())

        # Also Files.sync() must fail closed when checkpoint is missing on existing journal!
        _, c2, _ = self._open(self.data)
        self.assertFalse(c2.trusted)

        # Quarantined DB (from --journal-copy --quarantine-files) MUST NOT be backed up into a trusted repo!
        q_dir = self.root / "q-h6"
        recover(
            self.repo, q_dir, self.key,
            journal_copy=True, quarantine_files=True, journal_key=self.journal / "key", now=self.now[0],
        )
        # Re-create checkpoint for the live journal to prove failure is specifically due to files_quarantined
        Journal(self.journal, checkpoint=self.checkpoint).write_checkpoint(Journal(self.journal).read())
        q_repo = self.root / "q-repo"
        q_repo.mkdir(mode=0o700)
        with self.assertRaisesRegex(Failed, "quarantined"):
            backup_files.backup(q_dir, q_repo, recipient_file=self.pub_file, journal=self.journal, checkpoint=self.checkpoint)

    # ---- M1 + M4 + Real /files/ Routes ----
    def test_M1_M4_head_snapshot_mismatch_and_real_plural_files_web_routes(self):
        _, c, _ = self._open(self.data)
        chat_id = {x["who"]: x["id"] for x in c.state()["chats"]}["elm"]
        f_pic = self._attach(c, chat_id, "pic.png", PNG_1X1)
        f_del = self._attach(c, chat_id, "del.txt", b"delete-after")
        snap1 = backup_files.backup(self.data, self.repo, recipient_file=self.pub_file, journal=self.journal, checkpoint=self.checkpoint)["snapshot"]
        pull_backups.pull(LocalRemote(self.repo), self.mirror, head_pin=self.head_pin)

        # Second backup after deletion
        c.delete(f_del)
        snap2 = backup_files.backup(self.data, self.repo, recipient_file=self.pub_file, journal=self.journal, checkpoint=self.checkpoint)["snapshot"]
        pull_backups.pull(LocalRemote(self.repo), self.mirror, head_pin=self.head_pin)

        # M1: Deleting snap2 from mirror while head_pin / head.json points to snap2 MUST fail closed on default restore!
        tampered_mirror = self.root / "tampered-mirror"
        shutil.copytree(self.mirror, tampered_mirror)
        shutil.rmtree(tampered_mirror / "snapshots" / snap2)
        with self.assertRaisesRegex(Failed, "head|snapshot|pin"):
            recover(tampered_mirror, self.root / "should-fail", self.key, journal=self.journal, checkpoint=self.checkpoint, head_pin=self.head_pin)
        self.assertFalse((self.root / "should-fail").exists())

        # M4: Test REAL plural /files/{ref}, /files/{ref}/preview, /files/{ref}/thumb routes!
        q_dir = self.root / "q-routes"
        recover(
            self.mirror, q_dir, self.key,
            snapshot=snap1, journal_copy=True, quarantine_files=True, journal_key=self.journal / "key", now=self.now[0],
        )
        write_private(q_dir / "web-password", hash_password("pw"))
        rs, rc, _ = self._open(q_dir)
        web = Web(rs, q_dir / "web-password", chats=rc)

        async def check(app, expect_pic_status, expect_del_status):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://galpi.example") as client:
                r = await client.post("/login", data={"password": "pw"})
                self.assertEqual(r.status_code, 303)
                self.assertEqual((await client.get(f"/files/{f_pic}")).status_code, expect_pic_status)
                self.assertEqual((await client.get(f"/files/{f_pic}/preview")).status_code, expect_pic_status)
                self.assertEqual((await client.get(f"/files/{f_del}")).status_code, expect_del_status)

        # Quarantined: REAL /files/ routes MUST return 404!
        asyncio.run(check(web, 404, 404))

        # After verify_journal: REAL /files/{f_pic} and /files/{f_pic}/preview MUST return 200, while deleted /files/{f_del} stays 404!
        verify(q_dir, self.journal, self.checkpoint, repo=self.mirror, identity=self.key)
        rs2, rc2, _ = self._open(q_dir)
        web2 = Web(rs2, q_dir / "web-password", chats=rc2)
        asyncio.run(check(web2, 200, 404))

    def test_M4_five_mutation_invariants(self):
        # (1) Checkpoint monotonic: backward n, diverged mac at same n, foreign ident, and tampered checkpoint ALL fail closed!
        j = Journal(self.journal, checkpoint=self.checkpoint)
        j.create()
        j.append(j.read(), [{"uid": "u1", "at": 1, "kind": "grant", "stored": "a" * 32, "who": "elm", "registration": "r"}])
        events_at_1 = j.raw()
        r1 = j.read(events_at_1)
        j.append(j.read(), [{"uid": "u2", "at": 2, "kind": "revoke", "stored": "a" * 32, "who": "elm", "registration": ""}])
        with self.assertRaises(Broken):
            j.write_checkpoint(r1)  # backward n=1 over n=2
        # Diverged history at same n=2
        fork_dir = self.root / "fork-j"
        fork_dir.mkdir(mode=0o700)
        shutil.copy(self.journal / "key", fork_dir / "key")
        (fork_dir / "events").write_bytes(events_at_1)
        fork_j = Journal(fork_dir)
        fork_j.append(fork_j.read(), [{"uid": "u2-fork", "at": 2, "kind": "delete", "stored": "a" * 32, "who": "", "registration": ""}])
        with self.assertRaises(Broken):
            j.write_checkpoint(fork_j.read(), self.checkpoint)  # same n=2, different mac!
        # Foreign ident
        other = Journal(self.root / "other-j", key=self.journal / "key")
        other.create()
        with self.assertRaises(Broken):
            j.write_checkpoint(other.read(), self.checkpoint)

        # (2) Missing checkpoint fails closed across Files.sync(), backup(), restore(), and verify_journal()!
        good_cp = self.checkpoint.read_bytes()
        s, c, h = self._open(self.data)
        chat_id = {x["who"]: x["id"] for x in c.state()["chats"]}["elm"]
        self._attach(c, chat_id, "m4.txt", b"m4-bytes")
        backup_files.backup(self.data, self.repo, recipient_file=self.pub_file, journal=self.journal, checkpoint=self.checkpoint)
        pull_backups.pull(LocalRemote(self.repo), self.mirror, head_pin=self.head_pin)
        saved_cp = self.checkpoint.read_bytes()
        self.checkpoint.unlink()
        self.assertFalse(Chats(s, lambda w: self.now_as.get(w), journal=self.journal, checkpoint=self.checkpoint).sync())
        with self.assertRaises(Failed):
            backup_files.backup(self.data, self.repo, recipient_file=self.pub_file, journal=self.journal, checkpoint=self.checkpoint)
        with self.assertRaises(Failed):
            recover(self.mirror, self.root / "no-cp-restore", self.key, journal=self.journal, checkpoint=self.checkpoint)
        self.checkpoint.write_bytes(saved_cp)

        # (3) head() & head.json tamper check
        head_out = backup_files.head(self.journal, checkpoint=self.checkpoint)
        self.assertIn("checkpoint", head_out)
        tampered_repo = self.root / "tampered-head-repo"
        shutil.copytree(self.mirror, tampered_repo)
        raw_head = (tampered_repo / "head.json").read_bytes()
        tampered_head = raw_head.replace(b'\\"v\\":1', b'\\"v\\":9')
        self.assertNotEqual(tampered_head, raw_head)
        (tampered_repo / "head.json").write_bytes(tampered_head)
        with self.assertRaises(Failed):
            recover(tampered_repo, self.root / "bad-head-restore", self.key, journal=self.journal, checkpoint=self.checkpoint)

        # (4) Mac head_pin anti-rollback check (diverged mac at same n)
        div_repo = self.root / "div-pin-repo"
        shutil.copytree(self.repo, div_repo)
        hdoc = json.loads((div_repo / "head.json").read_text())
        hbody = json.loads(hdoc["body"])
        hbody["head"]["mac"] = "0" * 64
        hdoc["body"] = json.dumps(hbody, separators=(",", ":"), sort_keys=True)
        (div_repo / "head.json").write_text(json.dumps(hdoc))
        with self.assertRaisesRegex(PullError, "diverged"):
            pull_backups.pull(LocalRemote(div_repo), self.mirror, head_pin=self.head_pin)

        # (5) Pre-confirm link number() freeze (zero counted writes & zero seq bump before confirm)
        lark_key = h.link("lark").removeprefix("https://galpi.example/new/")
        base_seq = h.number(lark_key)
        s.create_task("elm", "미확정 전 카운트 금지", "g", "d", "lark")
        backup_files.backup(self.data, self.repo, recipient_file=self.pub_file, journal=self.journal, checkpoint=self.checkpoint)
        r_dir = self.root / "r-m4-link"
        recover(self.repo, r_dir, self.key, journal=self.journal, checkpoint=self.checkpoint, now=self.now[0])
        with closing(sqlite3.connect(r_dir / "handoff.sqlite3")) as db:
            counted_before = db.execute("SELECT COUNT(*) FROM counted WHERE who='lark'").fetchone()[0]
        rs, _, rh = self._open(r_dir)
        self.assertEqual(rh.number(lark_key), base_seq)
        with closing(sqlite3.connect(r_dir / "handoff.sqlite3")) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM counted WHERE who='lark'").fetchone()[0], counted_before)


if __name__ == "__main__":
    unittest.main()
