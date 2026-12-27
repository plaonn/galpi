"""Synthetic counterexamples for assistant succession: user-screen-only provenance, basis/once, boundaries, compatibility, and UI."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
from starlette.testclient import TestClient

from admin import hash_password, write_private
from chat import Chats
from hooks import Hooks
import recovery
from store import Refused, Store, USER
from test_ui import Page, sync_playwright
from web import Web

HERE = Path(__file__).parent
NOW = 1_800_000_000
ONE = "1" * 32
TWO = "2" * 32
LIVE_TOKENS = {
    "lark": "lark-" + "a" * 40,
    "elm": "elm-" + "b" * 40,
    "spruce": "spruce-" + "c" * 40,
}
PASSWORD = "synthetic-password-only"


def _at(hours):
    return datetime.fromtimestamp(NOW + hours * 3600, timezone.utc)


def _dump(store):
    with closing(store._connect()) as db:
        return list(db.iterdump())


def _events_count(store, action=None):
    with closing(store._connect()) as db:
        if action:
            return db.execute("SELECT COUNT(*) FROM events WHERE action=?", (action,)).fetchone()[0]
        return db.execute("SELECT COUNT(*) FROM events").fetchone()[0]


class SuccessionStore(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.now = NOW
        self.names = {"lark", "elm", "spruce"}
        self.s = Store(Path(self.folder.name) / "handoff.sqlite3", lambda: set(self.names), lambda: self.now)
        self.addCleanup(self.s.close)
        self.c = Chats(self.s, lambda who: f"reg-{who}")
        self.h = Hooks(self.s, "https://galpi.example")

    def seed_lark(self):
        self.c.state()
        t = self.s.create_task("spruce", "주간 점검", "목적", "완료 기준", "lark", review=True)["task"]["id"]
        self.s.ack("lark", t, 1, _at(4))
        m = self.s.save_memo("lark", "공유 메모", "합성 메모 본문", ["ops"])["memo"]["id"]
        w_req = self.s.start_watch("spruce", "요청한 추적", "https://example.invalid/a", "변화", 60, _at(24), requester="lark")["watch"]["id"]
        w_run = self.s.start_watch("lark", "직접 돌리는 추적", "https://example.invalid/b", "변화", 60, _at(24), requester="spruce")["watch"]["id"]
        return t, m, w_req, w_run

    def test_store_succeed_refuses_assistant_actor_directly(self):
        self.seed_lark()
        preview = self.s.succession_preview("lark")
        before = _dump(self.s)
        for actor in ("elm", "lark", "spruce"):
            with self.subTest(actor=actor, form="legacy"):
                with self.assertRaises(Refused):
                    self.s.succeed(actor, "lark", "elm", "가비서가 받아")
            with self.subTest(actor=actor, form="full_args"):
                with self.assertRaises(Refused):
                    self.s.succeed(actor, "lark", "elm", basis=preview["basis"], once=ONE, source="web_ui")
        self.assertEqual(_dump(self.s), before)

    def test_store_succeed_refuses_missing_or_forged_source_basis_once(self):
        self.seed_lark()
        preview = self.s.succession_preview("lark")
        before = _dump(self.s)
        bad_calls = [
            dict(source=None, basis=preview["basis"], once=ONE),
            dict(source="mcp", basis=preview["basis"], once=ONE),
            dict(source="chat_quote", basis=preview["basis"], once=ONE),
            dict(source="web_ui", basis="", once=ONE),
            dict(source="web_ui", basis="z" * 64, once=ONE),
            dict(source="web_ui", basis=preview["basis"], once=""),
            dict(source="web_ui", basis=preview["basis"], once="short"),
            dict(source="web_ui", basis=preview["basis"], once="A" * 32),
        ]
        for kwargs in bad_calls:
            with self.subTest(kwargs=kwargs), self.assertRaises(Refused):
                self.s.succeed(USER, "lark", "elm", **kwargs)
        self.assertEqual(_dump(self.s), before)

    def test_store_succeed_disconnected_assistant_moves_tasks_memos_watches_and_logs_user_web_ui(self):
        t, m, w_req, w_run = self.seed_lark()
        self.names.remove("lark")
        preview = self.s.succession_preview("lark")
        self.assertFalse(preview["connected"])
        self.assertEqual(preview["candidates"], ["elm", "spruce"])
        self.assertEqual([x["id"] for x in preview["tasks"]], [t])
        self.assertEqual([x["id"] for x in preview["memos"]], [m])
        self.assertEqual([x["id"] for x in preview["watches"]], [w_req])
        self.assertEqual([x["id"] for x in preview["still_run_by_retired"]], [w_run])
        self.assertEqual(preview["counts"]["total"], 3)

        out = self.s.succeed(USER, "lark", "elm", basis=preview["basis"], once=ONE, source="web_ui")
        self.assertEqual(set(out["moved"]), {t, m, w_req})
        self.assertEqual(out["still_run_by_retired"], [w_run])

        task = self.s.get(t)
        self.assertEqual((task["worker"], task["holder"], task["acked"], task["turn"]), ("elm", "elm", False, 2))
        self.assertEqual(self.s.get(m)["owner"], "elm")
        self.assertEqual(self.s.get(w_req)["requester"], "elm")
        self.assertEqual(self.s.get(w_run)["run"]["owner"], "lark")

        for ref in (t, m, w_req):
            ev = [e for e in self.s.get(ref)["history"] if e["action"] == "승계"][-1]
            self.assertEqual(ev["actor"], USER)
            self.assertEqual(ev["from"], "lark")
            self.assertEqual(ev["to"], "elm")
            self.assertEqual(ev["source"], "web_ui")
            self.assertEqual(ev["once"], ONE)
            self.assertEqual(ev["basis"], preview["basis"])
            self.assertNotIn("user_quote", ev)

    def test_store_succeed_connected_assistant_warns_in_preview_and_keeps_connection(self):
        t, _, _, _ = self.seed_lark()
        preview = self.s.succession_preview("lark")
        self.assertTrue(preview["connected"])
        out = self.s.succeed(USER, "lark", "elm", basis=preview["basis"], once=ONE, source="web_ui")
        self.assertIn(t, out["moved"])
        self.assertIn("lark", self.names)

    def test_store_succeed_refuses_unregistered_self_and_user_targets(self):
        self.seed_lark()
        preview = self.s.succession_preview("lark")
        before = _dump(self.s)
        for retired, successor in (("lark", "ghost"), ("lark", "lark"), ("lark", USER), (USER, "elm")):
            with self.subTest(retired=retired, successor=successor):
                with self.assertRaises(Refused):
                    self.s.succeed(USER, retired, successor, basis=preview["basis"], once=ONE, source="web_ui")
        self.assertEqual(_dump(self.s), before)

    def test_store_succeed_refuses_stale_basis_when_task_added_or_turn_changed_or_memo_or_watch_changed(self):
        # 1. New task added after preview
        self.seed_lark()
        preview = self.s.succession_preview("lark")
        self.s.create_task("spruce", "추가 작업", "목적", "완료", "lark")
        before = _dump(self.s)
        with self.assertRaises(Refused):
            self.s.succeed(USER, "lark", "elm", basis=preview["basis"], once=ONE, source="web_ui")
        self.assertEqual(_dump(self.s), before)

        # 2. Task turn changed after preview
        preview = self.s.succession_preview("lark")
        t_id = preview["tasks"][0]["id"]
        self.s.done("lark", t_id, 1, "completed", "결과 제출")
        before = _dump(self.s)
        with self.assertRaises(Refused):
            self.s.succeed(USER, "lark", "elm", basis=preview["basis"], once=ONE, source="web_ui")
        self.assertEqual(_dump(self.s), before)

        # 3. Memo modified after preview
        preview = self.s.succession_preview("lark")
        self.s.save_memo("lark", "공유 메모 수정", "수정 본문", ["ops"], memo="M-1", version=1)
        before = _dump(self.s)
        with self.assertRaises(Refused):
            self.s.succeed(USER, "lark", "elm", basis=preview["basis"], once=ONE, source="web_ui")
        self.assertEqual(_dump(self.s), before)

        # 4. Watch request added after preview
        preview = self.s.succession_preview("lark")
        self.s.start_watch("spruce", "새 추적", "https://example.invalid/c", "변화", 60, _at(24), requester="lark")
        before = _dump(self.s)
        with self.assertRaises(Refused):
            self.s.succeed(USER, "lark", "elm", basis=preview["basis"], once=ONE, source="web_ui")
        self.assertEqual(_dump(self.s), before)

    def test_store_succeed_same_once_replays_first_result_and_refuses_mismatched_reuse(self):
        self.seed_lark()
        preview = self.s.succession_preview("lark")
        first = self.s.succeed(USER, "lark", "elm", basis=preview["basis"], once=ONE, source="web_ui")
        # Create a brand-new task for lark after succession; replaying ONE must NOT move it!
        later_task = self.s.create_task("spruce", "나중 작업", "목적", "완료", "lark")["task"]["id"]
        count_before = _events_count(self.s, "승계")

        replay = self.s.succeed(USER, "lark", "elm", basis=preview["basis"], once=ONE, source="web_ui")
        self.assertEqual(replay, first)
        self.assertEqual(_events_count(self.s, "승계"), count_before)
        self.assertEqual(self.s.get(later_task)["worker"], "lark")

        # Reusing the same once for a different target or basis must be refused
        for bad in (
            dict(retired="lark", successor="spruce", basis=preview["basis"]),
            dict(retired="lark", successor="elm", basis=self.s.succession_preview("lark")["basis"]),
        ):
            with self.subTest(bad=bad), self.assertRaises(Refused):
                self.s.succeed(USER, bad["retired"], bad["successor"], basis=bad["basis"], once=ONE, source="web_ui")
        self.assertEqual(_events_count(self.s, "승계"), count_before)

    def test_store_succeed_concurrent_different_requests_move_only_once(self):
        self.seed_lark()
        preview = self.s.succession_preview("lark")
        barrier = threading.Barrier(2)

        def run_one(successor, once_val):
            barrier.wait()
            try:
                return ("ok", self.s.succeed(USER, "lark", successor, basis=preview["basis"], once=once_val, source="web_ui"))
            except Refused as err:
                return ("refused", str(err))

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda args: run_one(*args), [("elm", ONE), ("spruce", TWO)]))

        oks = [r for r in results if r[0] == "ok"]
        refused = [r for r in results if r[0] == "refused"]
        self.assertEqual((len(oks), len(refused)), (1, 1))
        self.assertEqual(_events_count(self.s, "승계"), 3)

    def test_store_succeed_rollback_on_mid_transaction_exception(self):
        self.seed_lark()
        preview = self.s.succession_preview("lark")
        before = _dump(self.s)

        def boom(db, now):
            raise RuntimeError("synthetic mid-transaction failure")

        self.s.on_succeed = boom
        with self.assertRaisesRegex(RuntimeError, "synthetic mid-transaction failure"):
            self.s.succeed(USER, "lark", "elm", basis=preview["basis"], once=ONE, source="web_ui")
        self.assertEqual(_dump(self.s), before)

    def test_store_succeed_notifies_successor_via_hooks_and_recovery_handed_consistent(self):
        t, _, _, _ = self.seed_lark()
        self.names.remove("lark")
        preview = self.s.succession_preview("lark")
        self.s.succeed(USER, "lark", "elm", basis=preview["basis"], once=ONE, source="web_ui")

        news = self.h._news("elm")
        self.assertTrue(any(r["reason"] == "assigned" and f"T-{r['id']}" == t for r in news), news)

        # Recovery quarantine / HANDED query must handle new user-actor succession event cleanly
        recovery.prepare_restore(self.s.path, now=self.now + 60, snapshot="snap")
        with closing(self.s._connect()) as db:
            old = db.execute("SELECT who, ref, reason FROM recovery_old WHERE who='elm'").fetchall()
            self.assertTrue(any(f"T-{r['ref']}" == t and r["reason"] == "assigned" for r in old))


class SuccessionKeepsDoerAndCheckerApart(unittest.TestCase):
    """A succession never leaves one assistant both doing work and checking it. All-or-nothing: nothing moves."""

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.names = {"lark", "elm", "spruce"}
        self.s = Store(Path(self.folder.name) / "handoff.sqlite3", lambda: set(self.names), lambda: NOW)
        self.addCleanup(self.s.close)
        self.c = Chats(self.s, lambda who: f"reg-{who}")
        self.c.state()

    def asked(self, requester="elm", worker="lark", review=True):
        t = self.s.create_task(requester, "맡긴 점검", "목적", "완료 기준", worker, review=review)["task"]["id"]
        self.s.ack(worker, t, 1, _at(4))
        return t

    def submit(self, t, who="lark", outcome="completed"):
        return self.s.done(who, t, self.s.get(t)["turn"], outcome, "합성 결과")

    def hand_over(self, retired, successor, once=ONE):
        basis = self.s.succession_preview(retired)["basis"]
        return self.s.succeed(USER, retired, successor, basis=basis, once=once, source="web_ui")

    def assertKeptApart(self, retired, successor, *refs):
        self.s.save_memo(retired, f"함께 있는 메모 {retired}", "본문", ["t"])
        before = _dump(self.s)
        with self.assertRaises(Refused) as caught:
            self.hand_over(retired, successor, TWO)
        for ref in refs:
            self.assertIn(ref, str(caught.exception))
        self.assertEqual(_dump(self.s), before)

    def test_requester_cannot_be_succeeded_by_the_worker_whose_result_waits(self):
        t = self.asked()
        self.submit(t)
        self.assertKeptApart("elm", "lark", t)
        with self.assertRaises(Refused):
            self.s.done("lark", t, self.s.get(t)["turn"], "accepted", "스스로 수락")
        # The user's choice of anyone else still works, and that one checks the result
        self.assertIn(t, self.hand_over("elm", "spruce")["moved"])
        self.assertEqual(self.submit(t, "spruce", "accepted")["task"]["state"], "closed")

    def test_requester_cannot_be_succeeded_by_the_worker_before_the_checked_result_is_in(self):
        t = self.asked()
        self.assertKeptApart("elm", "lark", t)
        self.assertEqual(self.submit(t)["task"]["holder"], "elm")  # still checked by another

    def test_a_result_sent_back_still_needs_a_checker_other_than_the_worker(self):
        t = self.asked()
        self.submit(t)
        self.submit(t, "elm", "returned")
        self.assertKeptApart("elm", "lark", t)

    def test_two_successions_cannot_bring_a_result_back_to_its_own_doer(self):
        t = self.asked()
        self.submit(t)
        self.hand_over("lark", "elm")  # the doer hands over to the checker: elm judges what lark did
        self.assertKeptApart("elm", "lark", t)

    def test_nor_by_way_of_a_third_assistant(self):
        t = self.asked()
        self.submit(t)
        self.hand_over("lark", "spruce")
        self.assertKeptApart("elm", "lark", t)  # spruce is the worker now, but lark did what waits

    def test_two_successions_cannot_leave_the_doer_as_asker_of_unfinished_work(self):
        for sent_back in (True, False):
            with self.subTest(sent_back=sent_back):
                self.setUp()
                t = self.asked()
                if sent_back:
                    self.submit(t)
                    self.submit(t, "elm", "returned")
                self.hand_over("lark", "elm")  # elm now asks and does
                self.assertKeptApart("elm", "lark", t)

    def test_nobody_who_once_did_the_work_becomes_its_asker(self):
        t = self.asked()
        self.submit(t)
        self.submit(t, "elm", "returned")
        self.s.reassign("lark", t, "spruce", "합성 이관", "이어서")
        self.assertKeptApart("elm", "lark", t)  # else lark could take it back and close it alone

    def test_a_reported_failure_waiting_for_a_decision_is_not_decided_by_who_failed(self):
        t = self.asked(review=False)
        self.submit(t, outcome="not_completed")
        self.assertKeptApart("elm", "lark", t)

    def test_a_checked_watch_is_not_handed_to_the_one_who_runs_it(self):
        w = self.s.start_watch("lark", "검수하는 추적", "https://example.invalid/w", "변화", 60, _at(24),
                               requester="elm", review=True)["watch"]["id"]
        self.assertKeptApart("elm", "lark", w)
        self.assertIn(w, self.hand_over("elm", "spruce")["moved"])

    def test_work_with_no_check_asked_and_the_other_direction_still_move(self):
        plain = self.asked(review=False)
        w = self.s.start_watch("lark", "보고만 받는 추적", "https://example.invalid/p", "변화", 60, _at(24),
                               requester="elm")["watch"]["id"]
        moved = self.hand_over("elm", "lark")["moved"]
        self.assertIn(plain, moved)
        self.assertIn(w, moved)
        self.assertEqual(self.submit(plain)["task"]["state"], "closed")  # it closed on completion before, too

    def test_the_checker_may_still_take_over_from_the_worker(self):
        t = self.asked()
        self.submit(t)
        self.assertIn(t, self.hand_over("lark", "elm")["moved"])
        self.assertEqual(self.submit(t, "elm", "accepted")["task"]["state"], "closed")

    def test_the_users_own_review_is_not_in_the_way(self):
        t = self.s.create_task(USER, "사용자가 맡긴 점검", "목적", "완료 기준", "elm", review=True)["task"]["id"]
        self.s.ack("elm", t, 1, _at(4))
        self.submit(t, "elm")
        self.assertIn(t, self.hand_over("elm", "lark")["moved"])
        task = self.s.get(t)
        self.assertEqual((task["requester"], task["holder"], task["role"]), (USER, USER, "reviewer"))


class WatchReview(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.now = NOW
        self.s = Store(Path(folder.name) / "synthetic.db", lambda: {"elm", "lark", "spruce", "ash"}, lambda: self.now)
        self.addCleanup(self.s.close)
        self.c = Chats(self.s)
        self.c.state()
        self.w = self.s.start_watch("lark", "합성 추적", "예시", "변경", 60, _at(10), requester="elm")["watch"]["id"]
        self.s.report_check("lark", self.w, True)

    def move(self, old, new, once=ONE, basis=None):
        return self.s.succeed(USER, old, new, basis=basis or self.s.succession_preview(old)["basis"], once=once, source="web_ui")

    def test_failure_after_preview_invalidates_it_and_blocks_a_fresh_self_transfer(self):
        basis = self.s.succession_preview("elm")["basis"]
        self.s.report_check("lark", self.w, False, "실패")
        before = _dump(self.s)
        with self.assertRaisesRegex(Refused, "목록"):
            self.move("elm", "spruce", basis=basis)
        with self.assertRaisesRegex(Refused, self.w):
            self.move("elm", "lark")
        self.assertEqual(before, _dump(self.s))
        self.s.report_check("lark", self.w, True)
        self.move("elm", "lark")
        t = self.s.end_watch("lark", self.w, "정상 종료")["end_report"]
        self.assertFalse(t["review"])
        self.assertEqual(self.c.done("lark", t["id"], t["turn"], "completed", "정상")["task"]["state"], "closed")

    def test_unseen_interval_guards_run_owner_and_reassigned_repair_worker(self):
        self.now += 3 * 3600
        out = self.s.report_check("lark", self.w, True)["watch"]
        self.assertTrue(out["run"]["unseen"])
        task, = out["open_tasks"]
        self.s.reassign("lark", task, "spruce", "합성", "복구")
        with self.assertRaisesRegex(Refused, self.w):
            self.move("elm", "lark")
        with self.assertRaisesRegex(Refused, task):
            self.move("elm", "spruce")
        with self.assertRaisesRegex(Refused, task):
            self.move("spruce", "elm")
        self.move("elm", "ash")
        t = self.s.end_watch("lark", self.w, "종료")["end_report"]
        self.assertEqual(t["id"], task)
        with self.assertRaisesRegex(Refused, task):
            self.move("ash", "lark", TWO)
        x = self.c.done("spruce", task, t["turn"], "completed", "결과")["task"]
        self.assertEqual((x["holder"], x["role"]), ("ash", "reviewer"))

    def test_failure_racing_handover_never_allows_an_unchecked_report(self):
        preview = self.s.succession_preview("elm")
        gate = threading.Barrier(2)

        def transfer():
            gate.wait()
            try:
                self.move("elm", "lark", basis=preview["basis"])
                return True
            except Refused as err:
                self.assertIn(self.w, str(err))
                return False

        with ThreadPoolExecutor(1) as pool:
            moved = pool.submit(transfer)
            gate.wait()
            self.s.report_check("lark", self.w, False, "실패")
        t = self.s.end_watch("lark", self.w, "종료")["end_report"]
        self.assertEqual(t["requester"], "lark" if moved.result() else "elm")
        self.assertTrue(t["review"])
        if moved.result():
            with self.assertRaises(Refused):
                self.c.done("lark", t["id"], t["turn"], "completed", "결과")
        else:
            self.c.done("lark", t["id"], t["turn"], "completed", "결과")
            self.assertEqual(self.s.get(t["id"])["role"], "reviewer")
        self.assertEqual(self.s.get(t["id"])["state"], "open")

    def test_repair_done_racing_run_end_cannot_close_the_report(self):
        self.move("elm", "lark")
        self.now += 3 * 3600
        self.s.settle()
        repair, = self.s.get(self.w)["open_tasks"]
        gate = threading.Barrier(2)

        def finish_repair():
            gate.wait()
            try:
                self.s.done("lark", repair, 1, "completed", "복구")
                return True
            except Refused:
                return False

        with ThreadPoolExecutor(1) as pool:
            completed = pool.submit(finish_repair)
            gate.wait()
            report = self.s.end_watch("lark", self.w, "종료")["end_report"]
        self.assertEqual(report["id"] != repair, completed.result())
        self.assertTrue(report["review"])
        self.assertEqual(self.s.get(self.w)["open_tasks"], [report["id"]])
        with self.assertRaisesRegex(Refused, report["id"]):
            self.c.done("lark", report["id"], report["turn"], "completed", "보고")

    def test_reassign_does_not_turn_the_runner_into_an_independent_reviewer(self):
        self.move("elm", "lark")
        self.s.report_check("lark", self.w, False, "실패")
        task = self.s.end_watch("lark", self.w, "종료")["end_report"]["id"]
        t = self.s.reassign("lark", task, "spruce", "합성", "조치")
        with self.assertRaisesRegex(Refused, task):
            self.c.done("spruce", task, t["turn"], "completed", "보고")
        with self.assertRaises(Refused):
            self.s.reassign("spruce", task, "lark", "합성", "조치")
        self.move("lark", "ash", TWO)
        x = self.c.done("spruce", task, t["turn"], "completed", "보고")["task"]
        self.assertEqual((x["holder"], x["role"]), ("ash", "reviewer"))

    def test_expiry_promotes_the_same_repair_and_requires_a_user_selected_reviewer(self):
        original = self.move("elm", "lark")
        self.now += 3 * 3600
        task, = self.s.report_check("lark", self.w, True)["watch"]["open_tasks"]
        old = self.s.get(task)
        stale = self.s.succession_preview("lark")["basis"]
        self.now += 8 * 3600
        self.s.settle()
        t = self.s.get(task)
        self.assertTrue(t["review"])
        self.assertGreater(t["turn"], old["turn"])
        before = _dump(self.s)
        self.assertEqual(self.move("elm", "lark", basis=original["basis"]), original)
        with self.assertRaises(Refused):
            self.move("lark", "spruce", TWO, stale)
        for outcome in ("completed", "not_completed"):
            with self.assertRaisesRegex(Refused, task):
                self.c.done("lark", task, t["turn"], outcome, "보고")
        self.assertEqual(before, _dump(self.s))
        self.move("lark", "spruce", TWO)
        result = self.c.done("lark", task, t["turn"], "completed", "보고")["task"]
        self.assertEqual((result["holder"], result["role"]), ("spruce", "reviewer"))
        self.assertTrue(self.s.get(task)["history"][-2]["requester_only"])
        self.move("spruce", "ash", "3" * 32)
        self.move("ash", "spruce", "4" * 32)  # checking alone was never doing
        self.assertEqual(self.c.done("spruce", task, self.s.get(task)["turn"], "accepted", "확인")["task"]["result"], "accepted")

    def test_new_run_does_not_replace_the_old_runner_in_the_review_check(self):
        self.s.report_check("lark", self.w, False, "실패")
        self.s.start_watch("spruce", "합성 추적", "예시", "변경", 60, _at(12), take_over_reason="이어받음")
        w = self.s.get(self.w)
        self.assertEqual(w["run"]["owner"], "spruce")
        prior, = w["open_tasks"]
        t = self.s.reassign("lark", prior, "ash", "합성", "보고")
        with self.assertRaisesRegex(Refused, prior):
            self.move("elm", "lark")
        self.move("elm", "spruce")
        check = self.c.done("ash", prior, t["turn"], "completed", "이전 실행 보고")["task"]
        self.assertEqual((check["role"], check["holder"]), ("reviewer", "spruce"))

    def test_old_repair_judgment_cannot_accept_a_new_report(self):
        self.now += 3 * 3600
        self.s.settle()
        task, = self.s.get(self.w)["open_tasks"]
        prior = self.c.done("lark", task, 1, "not_completed", "복구 실패")["task"]
        self.assertEqual(prior["role"], "reviewer")
        self.now += 8 * 3600
        self.s.settle()
        t = self.s.get(task)
        self.assertEqual((t["holder"], t["role"]), ("lark", "worker"))
        with self.assertRaises(Refused):
            self.c.done("elm", task, prior["turn"], "accepted", "이전 판단")
        self.assertTrue(any(r["id"] == int(task[2:]) for r in Hooks(self.s, "https://galpi.example")._news("lark")))


class SuccessionBoundariesAndCompat(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.now = NOW
        self.names = {"lark", "elm"}
        self.s = Store(Path(self.folder.name) / "handoff.sqlite3", lambda: set(self.names), lambda: self.now)
        self.addCleanup(self.s.close)
        self.c = Chats(self.s, lambda who: f"reg-{who}")
        self.h = Hooks(self.s, "https://galpi.example")

    def test_post_succession_preserves_review_hold_open_decision_pending_inputs_and_seals_old_chat(self):
        chats = {c["who"]: c["id"] for c in self.c.state()["chats"] if c["base"]}
        lark_chat = chats["lark"]

        # 1. Earlier unrelated secret message in lark's chat + task with follow-up hold
        self.c.say(lark_chat, "CANARY-OLD-CHAT 옛 대화 비밀 메모")
        self.c.say(lark_chat, "검수 보류 작업 요청")
        m_ask = self.c.show(lark_chat)["messages"][-1]["id"]
        t_hold = self.c.register("lark", [m_ask], "보류 작업", "목적", "완료 기준", "lark", next_check=_at(3))["task"]["id"]
        self.c.say(lark_chat, "CANARY-HOLD-WORD 이 작업은 내가 직접 검수할게", task=t_hold)
        m_hold = self.c.show(lark_chat)["messages"][-1]["id"]
        self.c.record_review_term(
            "lark", t_hold, 1, "hold", source_message=m_hold,
            quote="이 작업은 내가 직접 검수할게", quote_start=len("CANARY-HOLD-WORD "),
            quote_end=len("CANARY-HOLD-WORD 이 작업은 내가 직접 검수할게"), scope="task",
        )

        # 2. Task with open decision
        t_dec = self.c.give("lark", "결정 대기 작업")["task"]
        self.c.propose("lark", t_dec, "방식 선택", ["안 A", "안 B"], "", "합성 선택")

        # 3. Task with unclassified pending input in a follow-up message
        self.c.say(lark_chat, "미분류 작업 요청")
        m_pend_ask = self.c.show(lark_chat)["messages"][-1]["id"]
        t_pend = self.c.register("lark", [m_pend_ask], "미분류 작업", "목적", "완료 기준", "lark", next_check=_at(3))["task"]["id"]
        self.c.say(lark_chat, "CANARY-PENDING-WORD 후속 지시야")
        m_pend = self.c.show(lark_chat)["messages"][-1]["id"]

        # 4. Single-task branch belonging only to lark (goes_along=True for reassign, MUST NOT transfer on succession!)
        branch = self.c.open("lark", "단일 작업 갈래")["id"]
        self.c.say(branch, "갈래 단일 작업 요청")
        m_branch = self.c.read(branch, me="lark")["waiting"][-1]["id"]
        t_branch = self.c.reply("lark", branch, [m_branch], "CANARY-BRANCH-REPLY 갈래 답장", "taking", "갈래 작업", "완료", _at(4))["task"]["id"]
        self.c.say(branch, "CANARY-BRANCH-FOLLOWUP 갈래 후속 말")
        self.assertTrue(self.c.task(t_branch)["goes_along"])

        # Succeed lark -> elm as USER from web_ui
        self.names.remove("lark")
        preview = self.s.succession_preview("lark")
        self.s.succeed(USER, "lark", "elm", basis=preview["basis"], once=ONE, source="web_ui")

        # Elm cannot read lark's old base chat OR lark's single-task branch!
        with self.assertRaises(Refused):
            self.c.read(lark_chat, me="elm")
        with self.assertRaises(Refused):
            self.c.read(branch, me="elm")
        branch_after = next(c for c in self.c.state()["chats"] if c["id"] == branch)
        self.assertEqual(branch_after["who"], "lark")
        elm_base = chats["elm"]
        self.assertEqual(self.c.task(t_branch)["chat"], elm_base)
        elm_seen = json.dumps(self.c.read(elm_base, me="elm"), ensure_ascii=False)
        self.assertNotIn("CANARY-BRANCH-REPLY", elm_seen)
        self.assertNotIn("CANARY-BRANCH-FOLLOWUP", elm_seen)

        # User can still read lark's old branch verbatim
        old_branch_texts = [m["text"] for m in self.c.show(branch)["messages"]]
        self.assertTrue(any("CANARY-BRANCH-REPLY" in txt for txt in old_branch_texts))
        self.assertTrue(any("CANARY-BRANCH-FOLLOWUP" in txt for txt in old_branch_texts))

        # Post-succession question, decision, and result on t_branch appear in elm's base chat, not lark's old branch
        q_after = self.c.contact("elm", "question", "승계 후 확인", "진행해도 될까요?", ref=t_branch, asks="answer")
        self.assertEqual(q_after["chat"], elm_base)
        d_after = self.c.propose("elm", t_branch, "승계 후 선택", ["A", "B"], "", "이유")["decision"]["id"]
        self.c.decide(d_after, "A")
        self.c.answer(q_after["contact"], "네")
        t_branch_turn = self.s.get(t_branch)["turn"]
        self.c.done("elm", t_branch, t_branch_turn, "completed", "승계 후 결과 제출", ["근거"])
        elm_show = self.c.show(elm_base)
        branch_show = self.c.show(branch)
        self.assertTrue(any(d["id"] == d_after for d in elm_show["decisions"]))
        self.assertTrue(any(r["task"] == t_branch for r in elm_show["results"]))
        self.assertFalse(any(d["id"] == d_after for d in branch_show["decisions"]))
        self.assertFalse(any(r["task"] == t_branch for r in branch_show["results"]))

        # Review hold is preserved & sealed from elm
        rec_hold = self.s.get(t_hold)
        rec_hold["history"] = self.c.sealed_history(t_hold, "elm", rec_hold["history"])
        rec_hold.update(self.c.about(t_hold, "elm"))
        self.assertEqual(rec_hold["review_terms"]["state"], "held")
        rec_hold_json = json.dumps(rec_hold, ensure_ascii=False)
        self.assertNotIn("CANARY-OLD-CHAT", rec_hold_json)
        self.assertNotIn("CANARY-HOLD-WORD", rec_hold_json)
        self.assertNotIn("CANARY-OLD-CHAT", json.dumps(self.c.waiting("elm"), ensure_ascii=False))
        with self.assertRaises(Refused):
            self.c.done("elm", t_hold, rec_hold["turn"], "completed", "바로 보고", ["근거"], report_only=True,
                        contract={"v": 1, "scope": "delivery", "outside": "none", "status": "completed", "pending": [], "follow_up": "none", "sources": [m_ask], "late": True})

        # Open decision still blocks report_only
        rec_dec = self.s.get(t_dec)
        with self.assertRaises(Refused):
            self.c.done("elm", t_dec, rec_dec["turn"], "completed", "바로 보고", ["근거"], report_only=True,
                        contract={"v": 1, "scope": "delivery", "outside": "none", "status": "completed", "pending": [], "follow_up": "none", "sources": [], "late": True})

        # Pending inputs still block & do not expose old words
        rec_pend = self.s.get(t_pend)
        about_pend = self.c.about(t_pend, "elm")
        self.assertTrue(about_pend["review_terms"]["pending_inputs"])
        self.assertNotIn("CANARY-PENDING-WORD", json.dumps(about_pend, ensure_ascii=False))
        with self.assertRaises(Refused):
            self.c.done("elm", t_pend, rec_pend["turn"], "completed", "바로 보고", ["근거"], report_only=True,
                        contract={"v": 1, "scope": "delivery", "outside": "none", "status": "completed", "pending": [], "follow_up": "none", "sources": [m_pend], "late": True})

    def test_legacy_succession_events_load_cleanly_in_store_web_hooks_and_recovery(self):
        # Insert a legacy 375c1b8-style succession event (assistant actor + user_quote, no source/once/basis)
        t = self.s.create_task("lark", "옛 작업", "목적", "완료", "lark")["task"]["id"]
        m = self.s.save_memo("lark", "옛 메모", "본문", ["old"])["memo"]["id"]
        w = self.s.start_watch("elm", "옛 추적", "https://example.invalid/old", "변화", 60, _at(24), requester="lark")["watch"]["id"]
        with closing(self.s._connect()) as db:
            db.execute("UPDATE tasks SET requester='elm', worker='elm', holder='elm', turn=2, acked_at=NULL WHERE id=1")
            db.execute("UPDATE memos SET owner='elm' WHERE id=1")
            db.execute("UPDATE watches SET requester='elm' WHERE id=1")
            legacy = json.dumps({"from": "lark", "to": "elm", "user_quote": "옛 인용 문구"}, ensure_ascii=False)
            db.execute("INSERT INTO events(at,actor,ref,action,turn,data) VALUES(?,?,?,?,?,?)", (self.now, "elm", t, "승계", 1, legacy))
            db.execute("INSERT INTO events(at,actor,ref,action,turn,data) VALUES(?,?,?,?,?,?)", (self.now, "elm", m, "승계", None, legacy))
            db.execute("INSERT INTO events(at,actor,ref,action,turn,data) VALUES(?,?,?,?,?,?)", (self.now, "elm", w, "승계", None, legacy))

        web = Web(self.s, Path(self.folder.name) / "none", chats=self.c)
        web._logged_in = lambda req: True
        client = TestClient(web, base_url="https://galpi.example")
        for ref in (t, m, w):
            r = client.get(f"/{ref}")
            self.assertEqual(r.status_code, 200)
            self.assertIn("옛 인용 문구", r.text)
        self.assertEqual(client.get("/records").status_code, 200)

    def test_new_succession_events_keep_schema_unchanged_and_render_in_records_web(self):
        with closing(self.s._connect()) as db:
            tables_before = sorted(r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'"))
        t = self.s.create_task("lark", "새 작업", "목적", "완료", "lark")["task"]["id"]
        m = self.s.save_memo("lark", "새 메모", "본문", ["new"])["memo"]["id"]
        w = self.s.start_watch("elm", "새 추적", "https://example.invalid/new", "변화", 60, _at(24), requester="lark")["watch"]["id"]
        preview = self.s.succession_preview("lark")
        self.s.succeed(USER, "lark", "elm", basis=preview["basis"], once=ONE, source="web_ui")

        with closing(self.s._connect()) as db:
            tables_after = sorted(r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'"))
        self.assertEqual(tables_after, tables_before)

        web = Web(self.s, Path(self.folder.name) / "none", chats=self.c)
        web._logged_in = lambda req: True
        client = TestClient(web, base_url="https://galpi.example")
        for ref in (t, m, w):
            r = client.get(f"/{ref}")
            self.assertEqual(r.status_code, 200)
            self.assertIn("사용자 화면", r.text)
            self.assertNotIn(ONE, r.text)


class SuccessionLiveMCPAndWeb(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.data = Path(temp.name)
        write_private(
            cls.data / "tokens",
            "".join(f"{n}:{hashlib.sha256(tok.encode()).hexdigest()}\n" for n, tok in LIVE_TOKENS.items()),
        )
        write_private(cls.data / "web-password", hash_password(PASSWORD))
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        cls.url = f"http://localhost:{port}"
        cls.log = open(cls.data / "log", "w+")
        cls.addClassCleanup(cls.log.close)
        cls.process = subprocess.Popen(
            [sys.executable, HERE / "server.py", "--data", cls.data, "serve", "--require-card-order", "v1", "--host-name", "localhost", "--port", str(port)],
            stdout=cls.log, stderr=cls.log,
        )
        cls.addClassCleanup(cls.process.wait)
        cls.addClassCleanup(cls.process.terminate)
        deadline = time.monotonic() + 20
        while True:
            try:
                httpx.get(cls.url + "/login")
                return
            except httpx.TransportError:
                if cls.process.poll() is not None or time.monotonic() > deadline:
                    raise AssertionError((cls.data / "log").read_text())
                time.sleep(0.05)

    def call_mcp(self, who, name, **args):
        async def go():
            async with streamablehttp_client(self.url + "/mcp", headers={"Authorization": f"Bearer {LIVE_TOKENS[who]}"}) as (r, w, _):
                async with ClientSession(r, w) as session:
                    await session.initialize()
                    return await session.call_tool(name, args)
        return asyncio.run(go())

    def browser(self):
        client = httpx.Client(base_url=self.url)
        self.addCleanup(client.close)
        r = client.post("/login", data={"password": PASSWORD})
        self.assertEqual(r.status_code, 303)
        client.headers["Cookie"] = r.headers["set-cookie"].split(";")[0]
        return client

    def db_snapshot(self):
        db_path = self.data / "handoff.sqlite3"
        with closing(Store(db_path, lambda: set(LIVE_TOKENS))._connect()) as db:
            return (
                [tuple(r) for r in db.execute("SELECT id, requester, worker, holder, turn, state FROM tasks ORDER BY id").fetchall()],
                [tuple(r) for r in db.execute("SELECT id, owner FROM memos ORDER BY id").fetchall()],
                [tuple(r) for r in db.execute("SELECT id, requester FROM watches ORDER BY id").fetchall()],
                [tuple(r) for r in db.execute("SELECT id, actor, ref, action, data FROM events ORDER BY id").fetchall()],
                db.execute("SELECT COUNT(*) FROM decisions").fetchone()[0],
                db.execute("SELECT COUNT(*) FROM contacts").fetchone()[0],
            )

    def test_watch_failure_after_legitimate_succession_needs_explicit_review(self):
        client = self.browser()

        def call(name, **args):
            res = self.call_mcp("lark", name, **args)
            self.assertFalse(res.isError, res.content)
            return res.structuredContent or json.loads(res.content[0].text)

        def move(old, new, once):
            preview = client.get("/api/succession/" + old).json()
            body = dict(retired=old, successor=new, basis=preview["basis"], once=once)
            result = client.post("/api/succession", headers={"Origin": self.url}, json=body)
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(client.post("/api/succession", headers={"Origin": self.url}, json=body).json(), result.json())
            return preview

        w = call("start_watch", title="합성", target="예시", condition="변경", every_minutes=60,
                 until=datetime.fromtimestamp(time.time() + 3600, timezone.utc).isoformat(), requester="elm")["watch"]["id"]
        call("report_check", watch=w, ok=True)
        move("elm", "lark", "5" * 32)
        call("report_check", watch=w, ok=False, note="실패")
        t = call("end_watch", watch=w, reason="종료")["end_report"]
        self.assertTrue(t["review"])
        args = dict(task=t["id"], turn=t["turn"], outcome="completed", summary="합성 결과")
        denied = self.call_mcp("lark", "done", **args)
        self.assertTrue(denied.isError)
        self.assertIn(t["id"], denied.content[0].text)
        preview = move("lark", "spruce", "6" * 32)
        self.assertTrue(next(x for x in preview["tasks"] if x["id"] == t["id"])["requester_only"])
        sent = call("done", **args)["task"]
        self.assertEqual((sent["worker"], sent["holder"], sent["role"]), ("lark", "spruce", "reviewer"))
        decision = dict(task=t["id"], turn=sent["turn"], outcome="accepted", summary="확인")
        self.assertTrue(self.call_mcp("lark", "done", **decision).isError)
        self.assertFalse(self.call_mcp("spruce", "done", **decision).isError)
        self.assertEqual(call("get_record", ref=t["id"])["result"], "accepted")

    def test_mcp_succeed_refuses_any_quote_and_any_caller_with_zero_state_and_event_change(self):
        client = self.browser()
        chats = {c["who"]: c["id"] for c in client.get("/api/state").json()["chats"] if c["base"]}
        exact_user_text = "lark의 일은 elm이 이어받아 줘"
        r = client.post(f"/api/say/{chats['lark']}", headers={"Origin": self.url}, json={"text": exact_user_text})
        self.assertEqual(r.status_code, 200)
        t_res = self.call_mcp("lark", "create_task", title="MCP 반례 작업", goal="목적", done_when="완료", worker="lark")
        self.assertFalse(t_res.isError, t_res.content)
        m_res = self.call_mcp("lark", "save_memo", title="MCP 반례 메모", body="본문", tags=["t"])
        self.assertFalse(m_res.isError, m_res.content)

        before = self.db_snapshot()
        quotes = [
            "아무 글자",
            exact_user_text,
            "가비서가 받아",
            "> 가비서가 받아",
            "가비서가 받지 마",
        ]
        for caller in ("spruce", "elm", "lark"):
            for quote in quotes:
                with self.subTest(caller=caller, quote=quote):
                    res = self.call_mcp(caller, "succeed", retired="lark", successor="elm", user_quote=quote)
                    self.assertTrue(res.isError, f"expected refusal for {caller} / {quote!r}")
                    self.assertIn("비서 메뉴", res.content[0].text)
        self.assertEqual(self.db_snapshot(), before)

    def test_web_succession_requires_login_same_origin_and_rejects_forged_body_fields(self):
        # Unauthenticated GET & POST -> 401
        self.assertEqual(httpx.get(self.url + "/api/succession/lark").status_code, 401)
        self.assertEqual(
            httpx.post(self.url + "/api/succession", headers={"Origin": self.url},
                       json={"retired": "lark", "successor": "elm", "basis": "0" * 64, "once": ONE}).status_code,
            401,
        )

        client = self.browser()
        t_res = self.call_mcp("spruce", "create_task", title="웹 반례 작업", goal="목적", done_when="완료", worker="spruce")
        self.assertFalse(t_res.isError, t_res.content)
        preview = client.get("/api/succession/spruce").json()
        self.assertGreaterEqual(preview["counts"]["total"], 1)

        before = self.db_snapshot()
        # Cross-origin -> 403
        bad_origin = client.post(
            "/api/succession",
            headers={"Origin": "https://evil.example"},
            json={"retired": "spruce", "successor": "elm", "basis": preview["basis"], "once": ONE},
        )
        self.assertEqual(bad_origin.status_code, 403)

        # Forged extra fields (actor, source, origin, user_quote) -> 400
        for extra in (
            {"actor": "user"},
            {"actor": "elm"},
            {"source": "web_ui"},
            {"origin": "web_ui"},
            {"user_quote": "가비서가 받아"},
        ):
            with self.subTest(extra=extra):
                resp = client.post(
                    "/api/succession",
                    headers={"Origin": self.url},
                    json={"retired": "spruce", "successor": "elm", "basis": preview["basis"], "once": ONE} | extra,
                )
                self.assertEqual(resp.status_code, 400)
        self.assertEqual(self.db_snapshot(), before)

        # A choice that would leave the worker checking itself is refused on the screen's own route, with its reason
        made = self.call_mcp("lark", "create_task", title="검수 분리 작업", goal="목적", done_when="완료", worker="spruce", review=True)
        self.assertFalse(made.isError, made.content)
        apart = client.get("/api/succession/lark").json()
        unchanged = self.db_snapshot()
        refused = client.post("/api/succession", headers={"Origin": self.url},
                              json={"retired": "lark", "successor": "spruce", "basis": apart["basis"], "once": "4" * 32})
        self.assertEqual(refused.status_code, 409, refused.text)
        self.assertIn("스스로 검수", refused.json()["message"])
        self.assertEqual(self.db_snapshot(), unchanged)

        # Legitimate logged-in same-origin request succeeds
        preview = client.get("/api/succession/spruce").json()
        ok = client.post(
            "/api/succession",
            headers={"Origin": self.url},
            json={"retired": "spruce", "successor": "elm", "basis": preview["basis"], "once": ONE},
        )
        self.assertEqual(ok.status_code, 200, ok.text)
        body = ok.json()
        self.assertTrue(body["moved"])
        # Replay with same once returns identical result
        again = client.post(
            "/api/succession",
            headers={"Origin": self.url},
            json={"retired": "spruce", "successor": "elm", "basis": preview["basis"], "once": ONE},
        )
        self.assertEqual(again.status_code, 200)
        self.assertEqual(again.json(), body)


@unittest.skipUnless(sync_playwright, "playwright is not installed")
class SuccessionUI(Page):
    names = {"elm", "lark", "spruce"}

    def setUp(self):
        self.names = {"elm", "lark", "spruce"}
        super().setUp()

    def open_chats(self, width):
        page, _, _ = self.list_at(width)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        return page.context, page, errors

    def test_who_menu_hides_succession_when_nothing_to_move_and_shows_on_disconnected_and_connected(self):
        # Initially lark has nothing movable -> succession button must NOT appear in whoMenu
        self.c.state()
        ctx, page, errors = self.open_chats(1280)
        try:
            page.locator('.who-more[aria-label="lark 더보기"]:visible').click()
            page.locator("#dialog").wait_for(state="visible")
            self.assertEqual(page.locator('#dialog button[data-succeed="lark"]').count(), 0)
            page.locator("#dialog button", has_text="닫기").click()
            page.locator("#dialog").wait_for(state="hidden")

            # Seed movable items + live watch run for lark while still connected
            t = self.s.create_task("spruce", "승계 UI 작업", "목적", "완료", "lark")["task"]["id"]
            self.s.save_memo("lark", "승계 UI 메모", "본문", ["ui"])
            self.s.start_watch("spruce", "승계 UI 요청 추적", "https://example.invalid/r", "조건", 60, _at(24), requester="lark")
            self.s.start_watch("lark", "승계 UI 실행 추적", "https://example.invalid/l", "조건", 60, _at(24), requester="spruce")

            page.reload()
            page.locator('.who-more[aria-label="lark 더보기"]:visible').click()
            btn = page.locator('#dialog button[data-succeed="lark"]')
            btn.wait_for()
            btn.click()

            # Connected warning + items + running watch + unchanged chat/connection note
            page.locator("#dialog .succeed-warn").wait_for()
            dialog_text = page.locator("#dialog").inner_text()
            self.assertIn("아직 연결된 비서", dialog_text)
            self.assertIn("승계 UI 작업", dialog_text)
            self.assertIn("승계 UI 메모", dialog_text)
            self.assertIn("승계 UI 요청 추적", dialog_text)
            self.assertIn("승계 UI 실행 추적", dialog_text)
            self.assertIn("대화 자체와 비서 연결은 그대로", dialog_text)
            page.locator("#dialog button", has_text="취소").click()
            page.locator("#dialog").wait_for(state="hidden")

            # Now disconnect lark -> still works via whoMenu, no active-connection warning, execute succession to elm!
            self.names.remove("lark")
            page.reload()
            page.locator('.who-more[aria-label="lark 더보기"]:visible').click()
            page.locator('#dialog button[data-succeed="lark"]').click()
            page.locator('#dialog input[name="who"][value="elm"]').wait_for()
            dialog_text = page.locator("#dialog").inner_text()
            self.assertNotIn("아직 연결된 비서", dialog_text)
            self.assertIn("연결이 끊긴 비서", dialog_text)
            page.locator('#dialog input[name="who"][value="elm"]').check(force=True)
            page.locator('#dialog button[type="submit"]').click()
            page.locator("#dialog").wait_for(state="hidden")

            # Verify moved in store and task history screen shows user-initiated succession wording
            self.assertEqual(self.s.get(t)["worker"], "elm")
            page.goto(self.url + f"#task/{t}")
            page.locator(".history", has_text="내가 lark의 일을 elm에게 넘겼어요").wait_for()
            self.assertEqual(errors, [])
        finally:
            ctx.close()

    def test_mobile_refusal_is_readable_in_the_modal_and_another_choice_works(self):
        self.c.state()
        t = self.s.create_task("elm", "검수 분리", "목적", "완료", "lark", review=True)["task"]["id"]
        ctx, page, errors = self.open_chats(390)
        try:
            page.set_viewport_size({"width": 390, "height": 720})
            page.locator('.who-more[aria-label="elm 더보기"]:visible').tap()
            page.locator('#dialog button[data-succeed="elm"]').tap()
            page.locator('#dialog button[type="submit"]').tap()
            notice = page.locator('#dialog [role="alert"]')
            notice.wait_for(timeout=3000)
            self.assertIn("스스로 검수", notice.inner_text())
            self.assertIn(t, notice.inner_text())
            self.assertTrue(notice.evaluate("""el => {
                const r = el.getBoundingClientRect();
                return r.top >= 0 && r.bottom <= innerHeight && el.scrollWidth <= el.clientWidth + 1
                  && el.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2));
            }"""))
            self.assertEqual(self.s.get(t)["requester"], "elm")
            page.locator('#dialog label', has_text="spruce").tap()
            page.locator('#dialog button[type="submit"]').tap()
            page.locator('#dialog').wait_for(state="hidden")
            self.assertEqual(self.s.get(t)["requester"], "spruce")
            self.assertFalse(errors)
        finally:
            ctx.close()

    def test_review_only_transfer_is_shown_before_confirmation(self):
        self.c.state()
        end = datetime.fromtimestamp(time.time() + 3600, timezone.utc)
        w = self.s.start_watch("lark", "합성", "예시", "변경", 60, end)["watch"]["id"]
        t = self.s.end_watch("lark", w, "조회 전 종료")["end_report"]
        self.assertTrue(t["review"])
        ctx, page, errors = self.open_chats(390)
        try:
            page.locator('.who-more[aria-label="lark 더보기"]:visible').tap()
            page.locator('#dialog button[data-succeed="lark"]').tap()
            item = page.locator("#dialog li", has_text=t["id"])
            self.assertIn("검수만 넘겨요. 담당은 lark 그대로", item.inner_text())
            page.locator('#dialog button[type="submit"]').tap()
            page.locator('#dialog').wait_for(state="hidden")
            after = self.s.get(t["id"])
            self.assertEqual((after["worker"], after["requester"], after["holder"]), ("lark", "elm", "lark"))
            page.goto(self.url + f"#task/{t['id']}")
            page.locator(".history", has_text="검수만 elm에게 넘겼어요").wait_for()
            self.assertFalse(errors)
        finally:
            ctx.close()

    def test_succession_dialog_reloads_when_basis_goes_stale_and_preserves_selected_recipient(self):
        self.c.state()
        self.s.create_task("spruce", "원래 작업", "목적", "완료", "lark")
        ctx, page, errors = self.open_chats(1280)
        try:
            page.locator('.who-more[aria-label="lark 더보기"]:visible').click()
            page.locator('#dialog button[data-succeed="lark"]').click()
            page.locator("#dialog", has_text="원래 작업").wait_for()

            # Select the second candidate (spruce, not candidates[0]=elm)
            page.locator('#dialog input[name="who"][value="spruce"]').check(force=True)

            # Mutate state behind the scenes so basis goes stale
            self.s.create_task("spruce", "뒤늦게 늘어난 작업", "목적", "완료", "lark")
            page.locator('#dialog button[type="submit"]').click()

            # Must refuse, reload preview showing the new task, AND keep spruce selected
            page.locator("#dialog", has_text="뒤늦게 늘어난 작업").wait_for()
            self.assertEqual(page.locator('#dialog input[name="who"]:checked').input_value(), "spruce")
            self.assertEqual(self.s.get("T-1")["worker"], "lark")
            self.assertEqual(errors, [])
        finally:
            ctx.close()

    def test_closing_dialog_during_inflight_preview_or_stale_submit_does_not_reopen(self):
        self.c.state()
        self.s.create_task("spruce", "경합 작업", "목적", "완료", "lark")
        ctx, page, errors = self.open_chats(390)
        try:
            # 1. Close via Escape while preview GET is held -> resolving it must NOT reopen #dialog
            page.evaluate("""() => {
              window.__realFetch = window.fetch.bind(window);
              window.__heldPreview = [];
              window.fetch = (u, opts) => (
                typeof u === "string" && u.startsWith("/api/succession/")
                  ? new Promise((resolve) => window.__heldPreview.push(() => resolve(window.__realFetch(u, opts))))
                  : window.__realFetch(u, opts)
              );
            }""")
            page.locator('.who-more[aria-label="lark 더보기"]:visible').click()
            page.locator('#dialog button[data-succeed="lark"]').click()
            page.wait_for_function("() => window.__heldPreview.length === 1")
            page.keyboard.press("Escape")
            page.locator("#dialog").wait_for(state="hidden")
            page.evaluate("() => window.__heldPreview.shift()()")
            page.wait_for_timeout(150)
            self.assertFalse(page.locator("#dialog").is_visible())

            # 2. Close via 취소 while stale POST is held -> 409 response must NOT reopen #dialog
            page.evaluate("""() => {
              window.__heldPost = [];
              window.fetch = (u, opts) => (
                u === "/api/succession"
                  ? new Promise((resolve) => window.__heldPost.push(() => resolve(window.__realFetch(u, opts))))
                  : window.__realFetch(u, opts)
              );
            }""")
            page.locator('.who-more[aria-label="lark 더보기"]:visible').click()
            page.locator('#dialog button[data-succeed="lark"]').click()
            page.locator('#dialog button[type="submit"]').wait_for()
            self.s.create_task("spruce", "전송 중 추가 작업", "목적", "완료", "lark")
            page.locator('#dialog button[type="submit"]').click()
            page.wait_for_function("() => window.__heldPost.length === 1")
            page.locator("#dialog button", has_text="취소").click()
            page.locator("#dialog").wait_for(state="hidden")
            page.evaluate("() => window.__heldPost.shift()()")
            page.wait_for_timeout(200)
            self.assertFalse(page.locator("#dialog").is_visible())
            self.assertEqual(errors, [])
        finally:
            ctx.close()

    def test_who_menu_succession_mobile_width_keyboard_and_focus_return(self):
        self.c.state()
        self.s.create_task("spruce", "모바일 키보드 작업 " + "가" * 30, "목적", "완료", "lark")
        self.names.remove("lark")
        for width in (390, 1280):
            with self.subTest(width=width):
                ctx, page, errors = self.open_chats(width)
                try:
                    trigger = page.locator('.who-more[aria-label="lark 더보기"]:visible')
                    trigger.focus()
                    page.keyboard.press("Enter")
                    page.locator('#dialog button[data-succeed="lark"]').wait_for()
                    self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))

                    # Open succession dialog via keyboard
                    page.locator('#dialog button[data-succeed="lark"]').focus()
                    page.keyboard.press("Enter")
                    page.locator('#dialog button[type="submit"]').wait_for()
                    self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                    self.assertTrue(page.locator("#dialog").evaluate("el => el.scrollWidth <= el.clientWidth + 1"))

                    # Close via Escape -> focus MUST return to the .who-more trigger button!
                    page.keyboard.press("Escape")
                    page.locator("#dialog").wait_for(state="hidden")
                    focused = page.evaluate('() => document.activeElement?.getAttribute("aria-label")')
                    self.assertEqual(focused, "lark 더보기")
                    self.assertEqual(errors, [])
                finally:
                    ctx.close()


if __name__ == "__main__":
    unittest.main()
