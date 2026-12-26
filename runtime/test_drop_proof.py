"""What admin.py drop-token asks for before it takes Mobile's plain token away, and who may change the token file meanwhile.
The command is the real one. Every token here is made up."""

import hashlib
import json
import os
from contextlib import closing
from pathlib import Path
import pty
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import admin
from admin import Tokens, write_private
from grants import ACCESS, GRACE, Grants
import test_oauth
import test_preissued as lark

HERE = Path(__file__).parent
WHO, ID, AUD = lark.WHO, lark.ID, "https://h.example/mcp"
setUpModule = test_oauth.setUpModule


class Data(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.data, self.now = Path(folder.name), int(time.time())
        write_private(self.data / "tokens", f"{WHO}:{hashlib.sha256(lark.HELD.encode()).hexdigest()}\n")
        write_private(self.data / "oauth.json", json.dumps({"base": "https://h.example", "owner": "o@example.com", "assistants": ["other"],
                                                            "login_check": "http://127.0.0.1:9/x", "preissued": lark.ENTRY}))
        self.g = Grants(self.data / "oauth.sqlite3", lambda: self.now)

    def connect(self):
        return self.g.connect(WHO, ID, AUD, replace=True)[:2]

    def turn(self, pair):
        return self.g.refresh(pair[1], ID)

    def proven(self):
        pair = self.turn(self.turn(self.connect()))
        self.g.confirm_use(pair[0], AUD)
        return pair

    def ready(self):
        return self.g.rotation_ready(WHO, ID, AUD)

    def kept(self):
        return WHO in Tokens(self.data / "tokens").load()

    def cli(self, *args):
        return subprocess.run([sys.executable, HERE / "admin.py", "--data", self.data, *args], capture_output=True, text=True, timeout=60)


class Proof(Data):
    def refused(self):
        self.assertFalse(self.ready())
        self.assertNotEqual(self.cli("drop-token", WHO).returncode, 0)
        self.assertTrue(self.kept())

    def test_the_first_answer_lost_keeps_the_token_and_the_retry_ends_the_sign_in(self):
        first = self.connect()
        self.turn(first)  # never arrives
        self.refused()
        self.now += GRACE + 1
        self.assertIsNone(self.turn(first))
        self.refused()

    def test_the_second_answer_lost_is_not_made_up_for_by_a_call_with_the_first(self):
        one = self.turn(self.connect())
        self.g.confirm_use(one[0], AUD)
        self.refused()  # one rotation, though its answer arrived
        self.turn(one)  # never arrives
        self.g.confirm_use(one[0], AUD)
        self.refused()

    def test_rotations_and_time_alone_prove_nothing(self):
        first = self.connect()
        pair = first
        for _ in range(5):
            pair = self.turn(pair)
        self.g.confirm_use(first[0], AUD)  # the access token of the consent itself
        self.now += 600
        self.refused()
        self.g.confirm_use(pair[0], AUD)
        self.assertTrue(self.ready())

    def test_a_retry_in_the_grace_period_starts_the_proof_over(self):
        first = self.connect()
        second = self.turn(first)
        third = self.turn(second)
        self.g.confirm_use(third[0], AUD)
        self.assertTrue(self.ready())
        again = self.turn(second)  # the token before the latest: not a second step of anything proven
        self.g.confirm_use(again[0], AUD)
        self.refused()
        onward = self.turn(again)
        self.refused()  # not before a call
        self.g.confirm_use(onward[0], AUD)
        self.assertTrue(self.ready())

    def test_a_call_counts_only_with_a_live_token_of_this_audience_and_the_proof_lapses_with_it(self):
        pair = self.turn(self.turn(self.connect()))
        self.g.confirm_use(pair[0], "https://elsewhere.example/mcp")
        self.g.confirm_use(pair[1], AUD)  # a refresh token is not a call
        self.refused()
        self.now += ACCESS
        self.g.confirm_use(pair[0], AUD)
        self.now -= ACCESS
        self.refused()  # what came too late was not noted
        self.g.confirm_use(pair[0], AUD)
        self.assertTrue(self.ready())
        self.now += ACCESS
        self.assertFalse(self.ready())

    def test_another_consent_client_or_mark_revocation_and_reuse_end_it(self):
        def marks():  # what the restore of an earlier version does: new marks, rotations left in place
            with closing(sqlite3.connect(self.g.path, isolation_level=None)) as db:
                db.execute("UPDATE generations SET generation=lower(hex(randomblob(16)))")

        ways = {"the same second, the same app": lambda pair: self.connect(),
                "another client": lambda pair: self.g.connect(WHO, lark.ID2, AUD, replace=True),
                "new marks by this version": lambda pair: self.g.renew_generations(),
                "new marks only": lambda pair: marks(),
                "signed out": lambda pair: self.g.give_up(pair[0], ID),
                "disconnected": lambda pair: self.g.disconnect(WHO)}
        for what, do in ways.items():
            with self.subTest(what):
                pair = self.proven()
                self.assertTrue(self.ready())
                do(pair)
                self.assertFalse(self.ready())
        pair = self.proven()
        marks()
        onward = self.turn(pair)  # the first step under the new mark does not inherit one from before
        self.g.confirm_use(onward[0], AUD)
        self.assertFalse(self.ready())

    def test_a_rotation_an_earlier_version_made_is_not_proven(self):
        pair = self.proven()
        with closing(sqlite3.connect(self.g.path, isolation_level=None)) as db:
            before = db.execute("SELECT * FROM receipts").fetchone()
        later = self.turn(pair)
        with closing(sqlite3.connect(self.g.path, isolation_level=None)) as db:  # as if it had written no receipt
            db.execute("INSERT OR REPLACE INTO receipts VALUES(?,?,?,?,?,?)", before)
        self.assertFalse(self.ready())
        onward = self.turn(later)
        self.g.confirm_use(onward[0], AUD)
        self.assertFalse(self.ready())  # one step under this version

    def test_the_table_holds_digests_only(self):
        pair = self.proven()
        with closing(sqlite3.connect(self.g.path)) as db:
            row = " ".join(map(str, db.execute("SELECT * FROM receipts").fetchone()))
        self.assertFalse([t for t in pair if t in row])


class Command(Data):
    def test_a_proven_sign_in_lets_the_token_go(self):
        self.proven()
        done = self.cli("drop-token", WHO)
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertFalse(self.kept())

    def test_just_restored_data_keeps_the_token_whatever_the_marker_is(self):
        marker = self.data / "restored"
        self.proven()
        for what, make, undo in (("a file", marker.touch, marker.unlink), ("a folder", marker.mkdir, marker.rmdir),
                                 ("a dangling link", lambda: marker.symlink_to("nowhere"), marker.unlink)):
            with self.subTest(what):
                make()
                done = self.cli("drop-token", WHO)
                self.assertNotEqual(done.returncode, 0)
                self.assertIn("restored", done.stderr)
                self.assertTrue(self.kept())
                undo()
        real = os.lstat

        def unreadable(path, *args, **more):
            if Path(path).name == "restored":
                raise PermissionError("made up")
            return real(path, *args, **more)

        with mock.patch("admin.os.lstat", unreadable), self.assertRaises(SystemExit):
            admin.drop_token(self.data, WHO)
        self.assertTrue(self.kept())

    def test_a_marker_that_appears_while_the_proof_is_checked_still_keeps_it(self):
        self.proven()
        real = Grants.rotation_ready

        def then_restored(*args, **more):
            out = real(*args, **more)
            (self.data / "restored").touch()
            return out

        with mock.patch.object(Grants, "rotation_ready", then_restored), self.assertRaises(SystemExit):
            admin.drop_token(self.data, WHO)
        self.assertTrue(self.kept())

    def held(self, change):
        """Stops `change`, running here, just before it writes the token file."""
        inside, go, real = threading.Event(), threading.Event(), admin.write_private

        def slow(path, text):
            if threading.current_thread().name == "held":
                inside.set()
                go.wait(30)
            real(path, text)

        patch = mock.patch("admin.write_private", slow)
        patch.start()
        self.addCleanup(patch.stop)
        thread = threading.Thread(target=change, name="held")
        thread.start()
        self.assertTrue(inside.wait(30))
        return thread, go

    def waits(self, *args):
        process = subprocess.Popen([sys.executable, HERE / "admin.py", "--data", self.data, *args], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        with self.assertRaises(subprocess.TimeoutExpired):
            process.wait(2)
        return process

    def test_a_token_issued_meanwhile_neither_brings_the_dropped_one_back_nor_is_lost(self):
        self.proven()
        thread, go = self.held(lambda: Tokens(self.data / "tokens").issue("someone"))
        process = self.waits("drop-token", WHO)
        go.set()
        thread.join()
        self.assertEqual(process.wait(30), 0)
        self.assertEqual(sorted(Tokens(self.data / "tokens").load()), ["someone"])

    def test_the_issue_command_waits_for_a_drop_and_a_revoke_for_an_issue(self):
        self.proven()
        thread, go = self.held(lambda: admin.drop_token(self.data, WHO))
        screen, terminal = pty.openpty()  # issue shows its token to a terminal only
        self.addCleanup(os.close, screen)
        self.addCleanup(os.close, terminal)
        process = subprocess.Popen([sys.executable, HERE / "admin.py", "--data", self.data, "issue", "someone"], stdout=terminal, stderr=subprocess.DEVNULL)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        with self.assertRaises(subprocess.TimeoutExpired):
            process.wait(2)
        go.set()
        thread.join()
        self.assertEqual(process.wait(30), 0)
        self.assertEqual(sorted(Tokens(self.data / "tokens").load()), ["someone"])
        mock.patch.stopall()
        thread, go = self.held(lambda: Tokens(self.data / "tokens").issue("more"))
        process = self.waits("revoke", "someone")
        go.set()
        thread.join()
        self.assertEqual(process.wait(30), 0)
        self.assertEqual(sorted(Tokens(self.data / "tokens").load()), ["more"])


class Served(lark.Mobile):
    """Which requests of the running server count as the app using what it was given."""

    def request(self, token, method="POST", body=None):
        return self.web.request(method, "/mcp", headers={"Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream"},
                                json=body).status_code

    def test_only_a_call_with_the_newest_access_token_counts(self):
        _, pair = self.connect(lark.MOBILE, WHO)
        first = self.again(lark.MOBILE, pair["refresh_token"]).json()
        second = self.again(lark.MOBILE, first["refresh_token"]).json()
        token = second["access_token"]
        self.request(token, "DELETE")
        self.request(token, body={"jsonrpc": "2.0", "method": "notifications/initialized"})  # no id: nothing is asked
        self.request(token, body=[{"jsonrpc": "2.0", "id": 1, "method": "ping"}])
        for other in (first["access_token"], lark.HELD, "made-up"):
            self.status(other)
        self.web.get("/api/looks", headers={"Authorization": f"Bearer {token}"})
        self.assertNotEqual(self.admin("drop-token", WHO), 0)
        self.assertEqual(self.call(token, "inbox")["me"], WHO)
        self.assertEqual(self.admin("drop-token", WHO), 0)
        log = (self.data / "log").read_text()
        self.assertFalse([t for t in (token, second["refresh_token"], lark.HELD) if t in log])


# the sign-in tests that Served borrows its app's side from run where they are
for name in [n for n in dir(lark.Mobile) if n.startswith("test_")]:
    setattr(Served, name, None)


if __name__ == "__main__":
    unittest.main()
