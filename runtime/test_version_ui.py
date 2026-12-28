"""Owner-only version info dialog through real server.py make_app + TLS + /login,
in Chromium and WebKit, at wide (desktop) and narrow (mobile touch) viewports.
Subclasses test_looks_ui.Settings so scripts/check.py automatically shards it into browser-*.
"""

from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time
import unittest

import uvicorn

from admin import Tokens, hash_password, write_private
from chat import Chats
from server import make_app
from store import Store
import test_looks_ui
from test_looks_ui import PASSWORD, WIDTHS, Error, sync_playwright
import version_info as vi

SHA1 = "1111111111111111111111111111111111111111"
SHA2 = "2222222222222222222222222222222222222222"
SHA3 = "3333333333333333333333333333333333333333"


@unittest.skipUnless(sync_playwright and shutil.which("openssl"), "playwright or openssl is not installed")
class VersionScreen(test_looks_ui.Settings):
    engine = "chromium"
    declared = True
    launch_mode = None  # None uses declared ("declared" if declared else "unknown"), or "starting"

    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.data = self.root / "data"
        self.data.mkdir()
        tokens = Tokens(self.data / "tokens")
        tokens.issue("alpha")
        write_private(self.data / "web-password", hash_password(PASSWORD))
        store = Store(self.data / "handoff.sqlite3", lambda: {"alpha"})
        chats = Chats(store)
        home = chats.state()["chats"][0]["id"]
        chats.say(home, "지어낸 확인 메시지")
        chats.reply("alpha", home, [chats.read(home)["waiting"][-1]["id"]], "네, 확인했습니다.", "noted")

        mode = self.launch_mode or ("declared" if self.declared else "unknown")
        vfile, hfile = None, None
        if mode == "declared":
            vfile = self.root / "version.json"
            hfile = self.root / "history.jsonl"
            # Seed 52 older synthetic records (> default page limit 50) + 4 recent records including failed attempt & rollback.
            base = datetime(2026, 12, 1, 0, 0, 0, tzinfo=timezone.utc)
            lines = []
            for i in range(52):
                st = (base + timedelta(hours=i * 2)).isoformat().replace("+00:00", "Z")
                ok = (base + timedelta(hours=i * 2, minutes=1)).isoformat().replace("+00:00", "Z")
                rec = vi.build_record(
                    record_id=f"old-{i + 1:03d}", build_id=f"personal-old-{i + 1:03d}",
                    full_sha=SHA1, included_prs=[i + 1],
                    deploy_started_at=st, deploy_succeeded_at=ok,
                )
                lines.append(vi._canonical_json(rec) + "\n")
            hfile.write_text("".join(lines), encoding="utf-8")
            os.chmod(hfile, 0o600)

            r1 = vi.build_record(
                record_id="dep-001", build_id="personal-20261226T100000Z-1111111",
                full_sha=SHA1, included_prs=[5],
                deploy_started_at="2026-12-26T09:59:00Z", deploy_succeeded_at="2026-12-26T10:00:00Z",
            )
            r2 = vi.build_record(
                record_id="dep-002", build_id="personal-20261226T110500Z-2222222",
                full_sha=SHA2, previous_sha=SHA1, included_prs=[6, 7],
                deploy_started_at="2026-12-26T11:04:00Z", deploy_succeeded_at="2026-12-26T11:05:00Z",
            )
            r3_fail = vi.build_record(
                record_id="dep-003-fail", build_id="personal-20261226T113000Z-3333333",
                full_sha=SHA3, previous_sha=SHA2, included_prs=[8],
                deploy_started_at="2026-12-26T11:30:00Z", deploy_ended_at="2026-12-26T11:32:00Z",
                deploy_outcome="failed",
            )
            r4_rb = vi.build_record(
                record_id="dep-004-rb", build_id="personal-20261226T120000Z-1111111-rb",
                full_sha=SHA1, previous_sha=SHA2, included_prs=[5],
                deploy_started_at="2026-12-26T11:59:20Z", deploy_succeeded_at="2026-12-26T12:00:00Z",
                is_rollback=True, rollback_from_build_id="personal-20261226T110500Z-2222222",
                rollback_to_build_id="personal-20261226T100000Z-1111111", rollback_reason_code="regression",
            )
            vi.append_history_record(hfile, r1)
            vi.append_history_record(hfile, r2)
            vi.append_history_record(hfile, r3_fail)
            vi.append_history_record(hfile, r4_rb)
            vi.write_current_file(vfile, {k: v for k, v in r4_rb.items() if k != "record_id"})
        elif mode == "starting":
            vfile = self.root / "starting-version.json"
            hfile = self.root / "starting-history.jsonl"
            r1 = vi.build_record(
                record_id="dep-prev-001", build_id="personal-20261226T100000Z-1111111",
                full_sha=SHA1, included_prs=[5],
                deploy_started_at="2026-12-26T09:59:00Z", deploy_succeeded_at="2026-12-26T10:00:00Z",
            )
            vi.append_history_record(hfile, r1)
            starting_launch = vi.build_record(
                build_id="personal-20261226T110500Z-2222222",
                full_sha=SHA2, previous_sha=SHA1, included_prs=[6, 7],
                deploy_started_at="2026-12-26T11:04:10Z",
                deploy_outcome="starting",
            )
            vi.write_current_file(vfile, starting_launch)
            self.starting_hfile = hfile

        key, cert = self.root / "key.pem", self.root / "cert.pem"
        subprocess.run(
            ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=localhost", "-keyout", key, "-out", cert],
            check=True, capture_output=True,
        )
        registry = vi.VersionRegistry.from_launch(version_file=vfile, history_file=hfile, environ={})
        server = uvicorn.Server(uvicorn.Config(
            make_app(self.data, ["localhost"], version=registry),
            port=0, log_level="critical", ssl_keyfile=str(key), ssl_certfile=str(cert),
        ))
        thread = threading.Thread(target=server.run)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(setattr, server, "should_exit", True)
        while not server.started:
            time.sleep(0.02)
        self.url = "https://localhost:%d" % server.servers[0].sockets[0].getsockname()[1]
        play = sync_playwright().start()
        self.addCleanup(play.stop)
        try:
            self.browser = getattr(play, self.engine).launch()
        except Error:
            self.skipTest(f"{self.engine} is not installed")
        self.addCleanup(self.browser.close)

    # Reuse the Settings browser helpers, not the appearance tests:
    # the version-only fixture registers only alpha and has no beta.
    # New appearance regressions belong to Settings and Webkit, not here.
    for _appearance_test in unittest.defaultTestLoader.getTestCaseNames(test_looks_ui.Settings):
        locals()[_appearance_test] = None
    del _appearance_test

    def open_version_dialog(self, page, width):
        if width == "narrow":
            page.goto(self.url + "/#chats")
            self.assertEqual(page.locator("#main .records, #main .looks-open, #main .version-open").count(), 0)
            trigger = page.locator("#main .settings-open")
            trigger.wait_for()
            self.assertGreaterEqual(trigger.bounding_box()["height"], 43.5)
            trigger.tap()
        else:
            self.assertEqual(page.locator(".sidebar .records, .sidebar .looks-open, .sidebar .version-open").count(), 0)
            trigger = page.locator("#settings-open")
            trigger.wait_for()
            trigger.click()
        page.locator("dialog.settings-dialog[open] #dialog-title").wait_for()
        looks_btn = page.locator("dialog.settings-dialog[open] .looks-open")
        btn = page.locator("dialog.settings-dialog[open] .version-open")
        self.assertEqual(looks_btn.count(), 1)
        self.assertEqual(btn.count(), 1)
        self.assertIn("비서 관리 ›", looks_btn.inner_text())
        self.assertIn("실행 버전 ›", btn.inner_text())
        self.assertGreaterEqual(btn.bounding_box()["height"], 43.5)
        if width == "narrow":
            btn.tap()
        else:
            btn.click()
        page.locator("dialog.version[open] #dialog-title").wait_for()

    def check_dialog_fit(self, page):
        self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth - innerWidth"), 0)
        box = page.locator("dialog.version").bounding_box()
        self.assertTrue(box["x"] >= 0 and box["x"] + box["width"] <= page.viewport_size["width"] + 0.5, box)
        self.assertLessEqual(
            page.evaluate("document.querySelector('dialog.version').scrollWidth - document.querySelector('dialog.version').clientWidth"),
            1,
        )
        small = page.evaluate("""() => [...document.querySelectorAll("dialog.version button, dialog.version input, dialog.version summary")]
            .filter((e) => e.getBoundingClientRect().height < 43.5).map((e) => e.outerHTML.slice(0, 80))""")
        self.assertEqual(small, [])

    def test_version_dialog_declared_lookup_transition_and_paginated_history(self):
        if not self.declared:
            return
        for width in WIDTHS:
            with self.subTest(width=width):
                _ctx, page = self.open(width)
                self.open_version_dialog(page, width)
                text = page.locator("dialog.version").inner_text()
                self.assertIn("personal-20261226T120000Z-1111111-rb", text)
                self.assertIn(SHA1, text)
                self.assertIn("롤백 배포", text)
                self.assertIn("선언된 공개 OCI 릴리즈 없음", text)
                self.assertIn("2026-12-26 21:00:00 KST", text)
                self.assertIn("2026-12-26 12:00:00 UTC", text)
                self.check_dialog_fit(page)

                submit = page.locator("dialog.version form.ver-lookup button[type=submit]")
                press = (lambda loc: loc.tap()) if width == "narrow" else (lambda loc: loc.click())

                # 1. Verified active historical lookup (2026-12-26 20:15:00 KST -> dep-002).
                page.locator("dialog.version input[name=at]").fill("2026-12-26 20:15:00")
                press(submit)
                out = page.locator("dialog.version .ver-lookup-out")
                out.locator(".ver-match").wait_for()
                out_text = out.inner_text()
                self.assertIn("현재 실행 중인 버전과 다른 시점의 배포예요.", out_text)
                self.assertIn("확인된 당시 운영 버전", out_text)
                self.assertIn("personal-20261226T110500Z-2222222", out_text)
                self.assertIn("#6, #7", out_text)

                # 2. Failed rollout transition window (2026-12-26 20:31:00 KST = 11:31:00 UTC) -> transition_uncertain.
                page.locator("dialog.version input[name=at]").fill("2026-12-26 20:31:00")
                press(submit)
                out.locator(".warn:has-text('단정할 수 없어요')").wait_for()
                trans_text = out.inner_text()
                self.assertIn("전환 직전 운영 버전 (단정 불가)", trans_text)
                self.assertIn("personal-20261226T113000Z-3333333", trans_text)
                self.assertIn("실패 시도", trans_text)

                # 3. Very old timestamp (record #1, outside first page of 50) still reconstructs accurately!
                page.locator("dialog.version input[name=at]").fill("2026-12-01T00:30:00Z")
                press(submit)
                out.locator(".ver-match:has-text('personal-old-001')").wait_for()

                # 4. Invalid timestamp shows inline error without closing the dialog.
                page.locator("dialog.version input[name=at]").fill("bad-time")
                press(submit)
                out.locator(".warn:has-text('시각 형식')").wait_for()

                # 5. Expand paginated history (56 total, first page 50) and load remaining 6 entries.
                summary = page.locator("dialog.version .ver-history > summary")
                self.assertIn("배포 이력 56건", summary.inner_text())
                press(summary)
                self.assertEqual(page.locator("dialog.version .ver-history .ver-entry").count(), 50)
                more_btn = page.locator("dialog.version .ver-more button", has_text="이전 이력 더 보기")
                more_btn.wait_for()
                self.check_dialog_fit(page)
                press(more_btn)
                page.wait_for_function("() => document.querySelectorAll('dialog.version .ver-history .ver-entry').length === 56")
                self.assertEqual(page.locator("dialog.version .ver-more button").count(), 0)

                close = page.locator("dialog.version .buttons button", has_text="닫기")
                press(close)
                page.wait_for_selector("dialog", state="hidden")
                self.assertEqual(page.evaluate("__refused"), [])
                self.assertEqual(self.broken, [])


class VersionScreenWebkit(VersionScreen):
    engine = "webkit"


class VersionScreenUnknown(VersionScreen):
    declared = False

    test_version_dialog_declared_lookup_transition_and_paginated_history = None

    def test_unknown_undeclared_launch_ui(self):
        for width in WIDTHS:
            with self.subTest(width=width):
                _ctx, page = self.open(width)
                self.open_version_dialog(page, width)
                text = page.locator("dialog.version").inner_text()
                self.assertIn("선언된 실행 버전 정보가 없는 실행이에요", text)
                self.assertIn("배포 이력 (없음)", text)
                self.assertIn("KST", text)
                self.assertIn("UTC", text)
                self.check_dialog_fit(page)
                self.assertEqual(page.evaluate("__refused"), [])
                self.assertEqual(self.broken, [])


class VersionScreenUnknownWebkit(VersionScreenUnknown):
    engine = "webkit"


class VersionScreenStarting(VersionScreen):
    declared = False
    launch_mode = "starting"

    test_version_dialog_declared_lookup_transition_and_paginated_history = None

    def test_starting_launch_ui_provisional_then_projected_without_restart(self):
        for width in WIDTHS:
            with self.subTest(width=width):
                _ctx, page = self.open(width)
                self.open_version_dialog(page, width)
                text = page.locator("dialog.version").inner_text()
                self.assertIn("personal-20261226T110500Z-2222222", text)
                self.assertIn("배포 확인 중", text)
                self.assertIn("시작 중 · 완료 시각 미확정", text)
                self.assertIn("2026-12-26 20:04:10 KST", text)
                self.assertNotIn("배포 완료", text)
                self.check_dialog_fit(page)
                close = page.locator("dialog.version .buttons button", has_text="닫기")
                (close.tap() if width == "narrow" else close.click())
                page.wait_for_selector("dialog", state="hidden")

        # Append matching terminal success record without restarting server; UI now reflects confirmed completion.
        r2 = vi.build_record(
            record_id="dep-next-002",
            build_id="personal-20261226T110500Z-2222222",
            full_sha=SHA2, previous_sha=SHA1, included_prs=[6, 7],
            deploy_started_at="2026-12-26T11:04:10Z", deploy_succeeded_at="2026-12-26T11:05:00Z",
        )
        vi.append_history_record(self.starting_hfile, r2, idempotent=True)

        for width in WIDTHS:
            with self.subTest(projected_width=width):
                _ctx, page = self.open(width)
                self.open_version_dialog(page, width)
                text = page.locator("dialog.version").inner_text()
                self.assertIn("personal-20261226T110500Z-2222222", text)
                self.assertNotIn("배포 확인 중", text)
                self.assertNotIn("완료 시각 미확정", text)
                self.assertIn("배포 완료", text)
                self.assertIn("2026-12-26 20:05:00 KST", text)
                self.assertIn("2026-12-26 11:05:00 UTC", text)
                self.check_dialog_fit(page)
                self.assertEqual(page.evaluate("__refused"), [])
                self.assertEqual(self.broken, [])

    def test_starting_launch_ui_failed_projection_never_shows_success(self):
        r_fail = vi.build_record(
            record_id="dep-next-fail",
            build_id="personal-20261226T110500Z-2222222",
            full_sha=SHA2, previous_sha=SHA1, included_prs=[6, 7],
            deploy_started_at="2026-12-26T11:04:10Z", deploy_ended_at="2026-12-26T11:04:55Z",
            deploy_outcome="failed",
        )
        vi.append_history_record(self.starting_hfile, r_fail, idempotent=True)

        for width in WIDTHS:
            with self.subTest(failed_width=width):
                _ctx, page = self.open(width)
                self.open_version_dialog(page, width)
                text = page.locator("dialog.version").inner_text()
                self.assertIn("personal-20261226T110500Z-2222222", text)
                self.assertIn("배포 실패", text)
                self.assertIn("실패 종료", text)
                self.assertIn("2026-12-26 20:04:55 KST", text)
                self.assertNotIn("배포 완료", text)
                self.assertNotIn("배포 확인 중", text)
                self.check_dialog_fit(page)
                self.assertEqual(page.evaluate("__refused"), [])
                self.assertEqual(self.broken, [])


class VersionScreenStartingWebkit(VersionScreenStarting):
    engine = "webkit"


if __name__ == "__main__":
    unittest.main()
