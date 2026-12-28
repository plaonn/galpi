"""Explicit restore confirmation gate tests for BOTH hooks webhooks (outbox/deliver) AND new-work counters (counted),
covering message, due, assigned, finished, and watch runs across restart, clock jumps, concurrency races,
repeated confirms, and credential/registration isolation. Made-up synthetic data only."""

import base64
from contextlib import closing
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import unittest
from urllib.request import Request, urlopen

from admin import Tokens, hash_password, write_private
import backup_files
from chat import Chats
from grants import Grants
from hooks import EVENT, Hooks
import recovery
from server import make_app, registrations
from recovery_fixture import confirm, recover
from store import Store


def _whsec(byte_val):
    return "whsec_" + base64.b64encode(bytes([byte_val]) * 32).decode()


@unittest.skipUnless(shutil.which("age") and shutil.which("age-keygen"), "age is not installed")
class RecoveryConfirmationGate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.data = self.root / "data"
        self.data.mkdir(mode=0o700)
        self.journal = self.root / "file-journal"
        self.checkpoint = self.root / "file-checkpoint"
        self.repo = self.root / "repo"
        self.restored = self.root / "restored"
        self.key = self.root / "key"
        subprocess.run(["age-keygen", "-o", str(self.key)], check=True, capture_output=True)
        self.recipient = subprocess.run(["age-keygen", "-y", str(self.key)], check=True, capture_output=True, text=True).stdout.strip()
        self.now = [1_900_000_000]
        self.members = {"elm", "lark", "spruce", "idle"}
        self.sent = []
        self.post_lock = threading.Lock()
        self.post_barrier = None

    def _at(self, offset_seconds):
        return datetime.fromtimestamp(self.now[0] + offset_seconds, timezone.utc)

    def _post(self, url, body, headers):
        msg = json.loads(body)
        if msg.get("type") == "verification":
            return 200, json.dumps({"challenge": msg["challenge"]}).encode()
        if self.post_barrier is not None:
            try:
                self.post_barrier.wait(timeout=2)
            except threading.BrokenBarrierError:
                pass
        with self.post_lock:
            self.sent.append((url, msg, headers))
        return 200, b""

    def _open_stack(self, data_dir):
        store = Store(data_dir / "handoff.sqlite3", lambda: set(self.members), lambda: self.now[0])
        chats = Chats(store, lambda who: f"reg-{who}", journal=self.journal, checkpoint=self.checkpoint)
        chats.tidy()
        hooks = Hooks(store, "https://galpi.example", self._post)
        return store, chats, hooks

    def _subscribe(self, hooks, who, url="https://receiver.invalid/hook", byte_val=1):
        ans = hooks.answer(
            who,
            {"id": 1, "method": "events/subscribe", "params": {"name": EVENT, "delivery": {"mode": "webhook", "url": url, "secret": _whsec(byte_val)}}},
        )
        self.assertIn("result", ans, ans)
        return ans["result"]["id"]

    def _backup_and_restore(self, into=None):
        backup_files.backup(self.data, self.repo, self.recipient, journal=self.journal, checkpoint=self.checkpoint)
        return recover(
            self.repo,
            into or self.restored,
            self.key,
            journal=self.journal,
            checkpoint=self.checkpoint,
            now=self.now[0],
        )

    def test_the_work_view_reads_a_restored_store_as_it_was_and_writes_nothing(self):
        store, chats, hooks = self._open_stack(self.data)
        branch = chats.open("elm", "작업 보기")["id"]
        chats.say(branch, "초안 써 줘")
        for title in ("가", "나", "다"):
            store.create_task("lark", title, "g", "d", "elm")
        first = chats.work_view("elm", limit=2)
        self._backup_and_restore()

        def dump(data):
            with closing(sqlite3.connect(data / "handoff.sqlite3")) as db:
                return list(db.iterdump())

        for confirmed in (False, True):
            if confirmed:
                confirm(self.restored, now=self.now[0])
            _, restored, _ = self._open_stack(self.restored)
            before = dump(self.restored)
            again = restored.work_view("elm", limit=2)
            rest = restored.work_view("elm", after=first["next"])
            self.assertEqual(again["total"], first["total"])
            self.assertEqual((again["items"], again["next"], "restarted" in rest), (first["items"], first["next"], False))
            self.assertEqual(dump(self.restored), before)

    def test_leftover_steps_from_before_the_restore_are_not_told_again(self):
        store, chats, hooks = self._open_stack(self.data)
        self._subscribe(hooks, "elm")
        branch = chats.open("elm", "남은 걸음")["id"]
        first = chats.change_steps("elm", branch, 0, "합성", [{"do": "add", "text": "초안"}])["steps"][0]["step"]
        chats.say(branch, "초안 써 줘")
        asked = chats.read(branch)["waiting"][-1]["id"]
        task = chats.reply("elm", branch, [asked], "맡을게요.", "taking", "초안", "끝냄", self._at(48 * 3600))["task"]["id"]
        chats.change_steps("elm", branch, chats.steps("elm", branch)["version"], "합성", [{"do": "own", "step": first, "task": task}])
        store.done("elm", task, 1, "completed", "끝", ["근거"])
        chats.act(task, 2, "accept")
        self.assertEqual([o["chat"] for o in chats.state()["orphans"]], [])  # not an hour or two old yet
        hooks.deliver()
        for wait in (3600, 3600):  # the end is noticed, then the reminder goes
            self.now[0] += wait
            hooks.deliver()

        def receipts(data):
            with closing(sqlite3.connect(data / "handoff.sqlite3")) as db:
                return [db.execute(f"SELECT reason,tries,received_at FROM {t} ORDER BY id").fetchall() for t in ("outbox", "reminders")]

        before = receipts(self.data)
        self.assertTrue(any(r[0] == "orphan" and r[2] for r in before[0]) and all(r[2] for r in before[1]))
        self._backup_and_restore()
        confirm(self.restored, now=self.now[0])
        self.sent.clear()
        _, _, restored = self._open_stack(self.restored)
        restored.deliver()
        self.assertEqual([m["data"] for _, m, _ in self.sent if m["data"]["reason"] == "due"], [])
        self.assertEqual(receipts(self.restored), before)  # what was received before the backup is still what is recorded

    def test_quarantine_blocks_webhooks_counted_and_watch_settle_across_restart_and_clock_jump(self):
        store, chats, hooks = self._open_stack(self.data)
        sub_elm = self._subscribe(hooks, "elm", "https://elm.invalid/hook", 1)
        sub_spruce = self._subscribe(hooks, "spruce", "https://spruce.invalid/hook", 2)
        lark_key = hooks.link("lark").removeprefix("https://galpi.example/new/")

        # Create every kind of pre-restore pending item:
        # 1. User messages for elm and lark
        base_chats = {c["who"]: c["id"] for c in chats.state()["chats"]}
        chats.say(base_chats["elm"], "복원 전 읽지 않은 메시지 1")
        chats.say(base_chats["elm"], "복원 전 읽지 않은 메시지 2")
        chats.say(base_chats["lark"], "나비서 복원 전 메시지")
        # 2. Assigned tasks (delivered, queued in outbox, and uncollected) + finished + due
        t_old = store.create_task("lark", "이미 보낸 일", "g", "d", "elm")["task"]["id"]
        hooks.deliver()
        t_queued = store.create_task("lark", "outbox 대기 일", "g", "d", "elm")["task"]["id"]
        hooks._do(
            "INSERT INTO outbox(id,sub,ref,turn,reason,at,due) VALUES(?,?,?,?,?,?,?)",
            "evt_stale_queued", sub_elm, int(t_queued[2:]), 1, "assigned", self.now[0], self.now[0],
        )
        t_due = store.create_task("lark", "기한 도래 일", "g", "d", "elm")["task"]["id"]
        store.ack("elm", t_due, 1, self._at(1800))
        t_lark_due = store.create_task("elm", "나비서 기한 일", "g", "d", "lark")["task"]["id"]
        store.ack("lark", t_lark_due, 1, self._at(1800))
        t_fin = store.create_task("spruce", "끝난 일", "g", "d", "lark")["task"]["id"]
        store.done("lark", t_fin, 1, "completed", "끝")
        # 3. Live watches for elm, lark, and spruce (will expire/stall after forward clock jump)
        store.start_watch("elm", "가비서 추적 1", "t1", "c1", 60, self._at(3600))
        store.start_watch("elm", "가비서 추적 2", "t2", "c2", 60, self._at(3600))
        store.start_watch("lark", "나비서 추적", "t3", "c3", 60, self._at(3600))
        store.start_watch("spruce", "다온 추적", "t4", "c4", 60, self._at(3600))

        # Record baseline lark counter before backup
        before_lark_seq = hooks.number(lark_key)
        self.assertGreater(before_lark_seq, 0)

        # Backup & restore
        out = self._backup_and_restore()
        self.assertEqual(out["confirmation"], "awaiting confirmation")
        st = backup_files.status(self.restored)
        self.assertEqual(st["state"], "awaiting confirmation")
        self.assertGreaterEqual(st["held_keys"], 6)
        self.assertEqual(st["pre_restore_runs"], 4)

        # Jump clock forward by 7 days so ALL due tasks and ALL watches would trigger if not quarantined!
        self.now[0] += 7 * 86400
        self.sent.clear()

        r_store, r_chats, r_hooks = self._open_stack(self.restored)
        with closing(sqlite3.connect(self.restored / "handoff.sqlite3")) as db:
            outbox_before = db.execute("SELECT id,tries,due FROM outbox ORDER BY id").fetchall()
            counted_before = db.execute("SELECT * FROM counted ORDER BY who,ref,turn,reason").fetchall()
            runs_before = db.execute("SELECT id,ended_at FROM runs ORDER BY id").fetchall()
            tasks_before = db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]

        # While quarantined: deliver(), number(), settle(), and restart MUST cause ZERO deliveries, ZERO count increases, ZERO side effects!
        r_hooks.deliver()
        r_store.settle()
        self.assertEqual(self.sent, [])
        self.assertEqual(r_hooks.number(lark_key), before_lark_seq)
        # Even creating a new task while quarantined must NOT deliver or bump counted before confirm!
        t_new_during_q = r_store.create_task("lark", "격리 중 새 일", "g", "d", "elm")["task"]["id"]
        r_hooks.deliver()
        self.assertEqual(self.sent, [])
        self.assertEqual(r_hooks.number(lark_key), before_lark_seq)

        # Simulate process restart while still quarantined
        r_store2, r_chats2, r_hooks2 = self._open_stack(self.restored)
        r_hooks2.deliver()
        r_store2.settle()
        self.assertEqual(self.sent, [])
        self.assertEqual(r_hooks2.number(lark_key), before_lark_seq)

        with closing(sqlite3.connect(self.restored / "handoff.sqlite3")) as db:
            self.assertEqual(db.execute("SELECT id,tries,due FROM outbox ORDER BY id").fetchall(), outbox_before)
            self.assertEqual(db.execute("SELECT * FROM counted ORDER BY who,ref,turn,reason").fetchall(), counted_before)
            # All 4 runs are STILL un-ended (no watch settlement side effect during quarantine!)
            self.assertEqual(db.execute("SELECT id,ended_at FROM runs ORDER BY id").fetchall(), runs_before)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], tasks_before + 1)

        # Explicit confirm!
        c1 = confirm(self.restored, now=self.now[0])
        self.assertEqual((c1["confirmed"], c1["already_confirmed"]), (True, False))

        # After confirm: deliver() sends MAX ONE bounded recovery notification per subscribed actor (+ genuinely new post-restore task),
        # and ZERO old keys (no old assigned/due/message/finished/outbox/watch flood)!
        r_hooks2.deliver()
        by_url = {}
        for url, msg, _hdrs in self.sent:
            by_url.setdefault(url, []).append(msg)

        elm_msgs = by_url.get("https://elm.invalid/hook", [])
        # Elm gets: 1 genuinely new task (t_new_during_q) + AT MOST 1 bounded recovery notification (message H-...), NOT 2 messages + 3 tasks + 2 watches!
        elm_new = [m for m in elm_msgs if m["data"]["ref"] == t_new_during_q]
        elm_rec = [m for m in elm_msgs if m["data"]["ref"] != t_new_during_q]
        self.assertEqual(len(elm_new), 1)
        self.assertEqual(len(elm_rec), 1)
        self.assertEqual(elm_rec[0]["name"], EVENT)
        self.assertEqual(elm_rec[0]["data"]["reason"], "message")
        self.assertTrue(elm_rec[0]["data"]["ref"].startswith("H-"))
        self.assertNotIn("evt_stale_queued", [m["eventId"] for m in elm_msgs])

        # Spruce had finished task + expired watch -> AT MOST 1 bounded recovery notification!
        spruce_msgs = by_url.get("https://spruce.invalid/hook", [])
        self.assertEqual(len(spruce_msgs), 1)
        self.assertEqual(spruce_msgs[0]["name"], EVENT)

        # Idle had NO restored work -> ZERO notifications!
        self.assertNotIn("https://idle.invalid/hook", by_url)

        # Mobile uses /new/<key> counter: moves by EXACTLY +1 (not +1 message +1 due +1 watch!) and stays stable on repeated polls!
        after_lark_seq = r_hooks2.number(lark_key)
        self.assertEqual(after_lark_seq % 1000, (before_lark_seq + 1) % 1000)
        self.assertGreater(after_lark_seq, 1000)  # in a range no number from before the restore was in
        self.assertEqual(r_hooks2.number(lark_key), after_lark_seq)
        self.assertEqual(r_hooks2.number(lark_key), after_lark_seq)

        # Repeated confirm is idempotent and sends nothing more, even after restart!
        self.sent.clear()
        c2 = confirm(self.restored, now=self.now[0] + 500)
        self.assertEqual((c2["confirmed"], c2["already_confirmed"], c2["confirmed_at"]), (True, True, c1["confirmed_at"]))
        r_store3, _, r_hooks3 = self._open_stack(self.restored)
        r_hooks3.deliver()
        self.assertEqual(self.sent, [])
        self.assertEqual(r_hooks3.number(lark_key), after_lark_seq)

        # Durable evidence recorded in status
        final_st = backup_files.status(self.restored)
        self.assertEqual(final_st["state"], "confirmed")
        notices = {n["who"]: n for n in final_st["notices"]}
        self.assertEqual(notices["elm"]["status"], "sent")
        self.assertIsNotNone(notices["elm"]["event_id"])
        self.assertEqual(notices["spruce"]["status"], "sent")
        self.assertEqual(notices["lark"]["link_status"], "counted")
        self.assertIsNotNone(notices["lark"]["link_at"])

    def test_concurrent_deliver_and_number_race_after_confirm_sends_max_one(self):
        store, chats, hooks = self._open_stack(self.data)
        self._subscribe(hooks, "elm", "https://elm.invalid/hook", 1)
        lark_key = hooks.link("lark").removeprefix("https://galpi.example/new/")
        base_chats = {c["who"]: c["id"] for c in chats.state()["chats"]}
        chats.say(base_chats["elm"], "경합 테스트 메시지")
        chats.say(base_chats["lark"], "나비서 경합 메시지")
        before_seq = hooks.number(lark_key)

        self._backup_and_restore()
        confirm(self.restored, now=self.now[0])
        self.sent.clear()

        # Barrier forces concurrent threads to collide inside deliver() and number()
        start = threading.Barrier(6)
        seqs, errors = [], []

        def run_deliver():
            try:
                _, _, h = self._open_stack(self.restored)
                start.wait()
                h.deliver()
            except Exception as e:  # noqa: BLE001
                errors.append(e)

        def run_number():
            try:
                _, _, h = self._open_stack(self.restored)
                start.wait()
                seqs.append(h.number(lark_key))
            except Exception as e:  # noqa: BLE001
                errors.append(e)

        threads = [threading.Thread(target=run_deliver) for _ in range(3)] + [threading.Thread(target=run_number) for _ in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(errors, [])
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(([n % 1000 for n in seqs], len(set(seqs))), ([(before_seq + 1) % 1000] * 3, 1))

    def test_backward_clock_and_skipped_when_already_handled_or_inbox_read(self):
        store, chats, hooks = self._open_stack(self.data)
        self._subscribe(hooks, "elm", "https://elm.invalid/hook", 1)
        self._subscribe(hooks, "spruce", "https://spruce.invalid/hook", 2)
        t_elm = store.create_task("lark", "곧 닫힐 일", "g", "d", "elm")["task"]["id"]
        t_spruce = store.create_task("lark", "인박스 읽을 일", "g", "d", "spruce")["task"]["id"]
        self._backup_and_restore()

        # Clock jumps BACKWARD by 2 hours!
        self.now[0] -= 7200
        confirm(self.restored, now=self.now[0])
        r_store, _, r_hooks = self._open_stack(self.restored)
        self.sent.clear()

        # Elm finishes the old task BEFORE deliver() -> no meaningful restored work remains -> skipped, ZERO webhook!
        r_store.done("elm", t_elm, 1, "completed", "이미 끝냄")
        # Spruce reads inbox BEFORE deliver() -> skipped, ZERO webhook!
        r_hooks.read_inbox("spruce")
        r_hooks.deliver()
        self.assertEqual(self.sent, [])
        notices = {n["who"]: n for n in backup_files.status(self.restored)["notices"]}
        self.assertEqual(notices["elm"]["status"], "skipped")
        self.assertEqual(notices["spruce"]["status"], "skipped")

    def test_uncertain_crash_mid_send_never_duplicates_on_restart(self):
        store, _, hooks = self._open_stack(self.data)
        self._subscribe(hooks, "elm", "https://elm.invalid/hook", 1)
        store.create_task("lark", "크래시 테스트", "g", "d", "elm")
        self._backup_and_restore()
        confirm(self.restored, now=self.now[0])

        def crash_post(url, body, headers):
            raise RuntimeError("network dropped mid-send")

        r_store = Store(self.restored / "handoff.sqlite3", lambda: set(self.members), lambda: self.now[0])
        r_hooks_crash = Hooks(r_store, "https://galpi.example", crash_post)
        r_hooks_crash.deliver()
        notices = {n["who"]: n for n in backup_files.status(self.restored)["notices"]}
        self.assertEqual(notices["elm"]["status"], "unknown")

        # Restart with healthy receiver: NEVER re-sends an uncertain recovery notice!
        self.sent.clear()
        _, _, r_hooks_ok = self._open_stack(self.restored)
        r_hooks_ok.deliver()
        self.assertEqual(self.sent, [])

    def test_post_restore_new_work_and_active_watch_resume_notifying_after_confirm(self):
        store, _, hooks = self._open_stack(self.data)
        self._subscribe(hooks, "elm", "https://elm.invalid/hook", 1)
        store.start_watch("elm", "살아있는 추적", "target", "cond", 60, self._at(10_000))
        self._backup_and_restore()
        confirm(self.restored, now=self.now[0])
        r_store, _, r_hooks = self._open_stack(self.restored)
        self.sent.clear()

        # Watch is still healthy at confirm time -> no pending task -> skipped (no spurious wake)
        r_hooks.deliver()
        self.assertEqual(self.sent, [])
        self.assertEqual({n["who"]: n["status"] for n in backup_files.status(self.restored)["notices"]}["elm"], "skipped")

        # Elm reports a live post-restore check -> watch leaves recovery_runs
        r_store.report_check("elm", "W-1", True, note="정상")
        # Now clock passes until -> genuinely post-restore watch expiry notifies normally!
        self.now[0] += 15_000
        r_store.settle()
        r_hooks.deliver()
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0][1]["data"]["reason"], "assigned")

    def test_no_credentials_in_backup_and_reconnect_prevents_old_grant_revival(self):
        # Put sensitive files in data dir (must NEVER enter backup or restored dir)
        write_private(self.data / "tokens", "")
        write_private(self.data / "web-password", hash_password("secret-pass"))
        write_private(
            self.data / "oauth.json",
            json.dumps({"base": "http://localhost:1", "owner": "owner@example.com", "assistants": ["elm"], "login_check": "http://127.0.0.1:2/oauth2/auth"}),
        )
        grants = Grants(self.data / "oauth.sqlite3", lambda: self.now[0])
        grants.connect("elm", "client-a", "http://localhost:1/mcp")
        old_gen = grants.generation("elm")
        (self.data / "looks.sqlite3").write_bytes(b"synthetic-looks-not-backed-up")

        tokens = Tokens(self.data / "tokens")
        lark_tok = tokens.issue("lark")
        of = registrations(tokens, type("O", (), {"generation": staticmethod(grants.generation)})())
        store = Store(self.data / "handoff.sqlite3", lambda: {"elm", "lark"}, lambda: self.now[0])
        chats = Chats(store, of, journal=self.journal, checkpoint=self.checkpoint)
        chats.tidy()
        base = {c["who"]: c["id"] for c in chats.state()["chats"]}
        held = chats.reserve(base["elm"], "doc.txt", 5)
        chats.part_path(held["stored"]).write_bytes(b"hello")
        f_id = chats.stage(held)["id"]
        chats.say(base["elm"], "파일", files=[f_id])
        chats.share(f_id, "lark", True)

        self._backup_and_restore()
        for excluded in ("tokens", "web-password", "oauth.json", "oauth.sqlite3", "looks.sqlite3"):
            self.assertFalse((self.restored / excluded).exists(), excluded)
        # Re-issue new token for lark + even if old oauth.sqlite3 were copied beside restored dir, restored marker rotates OAuth generations!
        write_private(self.restored / "tokens", "")
        write_private(self.restored / "web-password", hash_password("new-pass"))
        shutil.copy(self.data / "oauth.json", self.restored / "oauth.json")
        shutil.copy(self.data / "oauth.sqlite3", self.restored / "oauth.sqlite3")
        new_tokens = Tokens(self.restored / "tokens")
        new_lark_tok = new_tokens.issue("lark")
        self.assertNotEqual(new_lark_tok, lark_tok)
        make_app(self.restored, ["localhost"], journal=self.journal, checkpoint=self.checkpoint)
        new_grants = Grants(self.restored / "oauth.sqlite3", lambda: self.now[0])
        self.assertNotEqual(new_grants.generation("elm"), old_gen)
        # Neither elm (rotated OAuth generation) nor lark (new token) can read the old attachment grant without explicit re-share!
        new_of = registrations(new_tokens, type("O", (), {"generation": staticmethod(new_grants.generation)})())
        r_chats = Chats(Store(self.restored / "handoff.sqlite3", lambda: {"elm", "lark"}, lambda: self.now[0]), new_of, journal=self.journal, checkpoint=self.checkpoint)
        r_chats.tidy()
        self.assertEqual(r_chats.attachments("elm", "", new_of("elm"))["total"], 0)
        self.assertEqual(r_chats.attachments("lark", "", new_of("lark"))["total"], 0)

    def test_real_loopback_http_recovery_delivery(self):
        received = []

        class Receiver(BaseHTTPRequestHandler):
            def do_POST(self):
                msg = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                body = json.dumps({"challenge": msg["challenge"]}).encode() if msg.get("type") == "verification" else b""
                if msg.get("type") != "verification":
                    received.append(msg)
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        srv = ThreadingHTTPServer(("127.0.0.1", 0), Receiver)
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        self.addCleanup(th.join)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        endpoint = f"http://127.0.0.1:{srv.server_port}/"

        def loopback_post(url, body, headers):
            with urlopen(Request(endpoint, data=body, headers=headers), timeout=3) as resp:
                return resp.status, resp.read()

        store = Store(self.data / "handoff.sqlite3", lambda: {"elm", "lark"}, lambda: self.now[0])
        chats = Chats(store, lambda who: f"reg-{who}", journal=self.journal, checkpoint=self.checkpoint)
        chats.tidy()
        hooks = Hooks(store, "https://galpi.example", loopback_post)
        hooks.answer("elm", {"id": 1, "method": "events/subscribe", "params": {
            "name": EVENT, "delivery": {"mode": "webhook", "url": "https://receiver.invalid/hook", "secret": _whsec(9)}}})
        chat_id = {c["who"]: c["id"] for c in chats.state()["chats"]}["elm"]
        chats.say(chat_id, "loopback recovery message")
        self._backup_and_restore()
        received.clear()
        r_store = Store(self.restored / "handoff.sqlite3", lambda: {"elm", "lark"}, lambda: self.now[0])
        r_hooks = Hooks(r_store, "https://galpi.example", loopback_post)
        r_hooks.deliver()
        self.assertEqual(received, [])
        confirm(self.restored, now=self.now[0])
        r_hooks.deliver()
        self.assertEqual(len(received), 1)
        self.assertEqual(received[0]["data"], {"reason": "message", "ref": chat_id})


if __name__ == "__main__":
    unittest.main()
