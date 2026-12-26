"""Owner-only version info dialog through real server.py make_app + TLS + /login,
in Chromium and WebKit, at wide (desktop) and narrow (mobile touch) viewports.
Subclasses test_looks_ui.Settings so scripts/check.py automatically shards it into browser-*.
"""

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


@unittest.skipUnless(sync_playwright and shutil.which("openssl"), "playwright or openssl is not installed")
class VersionScreen(test_looks_ui.Settings):
    engine = "chromium"
    declared = True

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

        vfile, hfile = None, None
        if self.declared:
            vfile = self.root / "version.json"
            hfile = self.root / "history.jsonl"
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
            r3 = vi.build_record(
                record_id="dep-003-rb", build_id="personal-20261226T120000Z-1111111-rb",
                full_sha=SHA1, previous_sha=SHA2, included_prs=[5],
                deploy_started_at="2026-12-26T11:59:20Z", deploy_succeeded_at="2026-12-26T12:00:00Z",
                is_rollback=True, rollback_from_build_id="personal-20261226T110500Z-2222222",
                rollback_to_build_id="personal-20261226T100000Z-1111111", rollback_reason_code="regression",
            )
            vi.append_history_record(hfile, r1)
            vi.append_history_record(hfile, r2)
            vi.append_history_record(hfile, r3)
            vi.write_current_file(vfile, {k: v for k, v in r3.items() if k != "record_id"})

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

    # Override inherited test methods from Settings so this class only runs version UI tests.
    test_set_change_and_reset = None
    test_a_replaced_registration_loses_it_on_the_open_page = None
    test_a_token_and_a_sign_in_together_say_why_the_look_is_the_default = None

    def open_version_dialog(self, page, width):
        if width == "narrow":
            page.goto(self.url + "/#chats")
            btn = page.locator("#main .version-open")
            btn.wait_for()
            btn.tap()
        else:
            btn = page.locator("#version-open")
            btn.wait_for()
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

    def test_version_dialog_declared_lookup_and_history(self):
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

                # Reconstruct historical deployment at 2026-12-26 20:15:00 KST (11:15:00 UTC -> dep-002).
                page.locator("dialog.version input[name=at]").fill("2026-12-26 20:15:00")
                submit = page.locator("dialog.version form.ver-lookup button[type=submit]")
                (submit.tap() if width == "narrow" else submit.click())
                out = page.locator("dialog.version .ver-lookup-out")
                out.locator(".ver-match").wait_for()
                out_text = out.inner_text()
                self.assertIn("현재 실행 중인 버전과 다른 시점의 배포예요.", out_text)
                self.assertIn("personal-20261226T110500Z-2222222", out_text)
                self.assertIn("#6, #7", out_text)

                # Invalid timestamp shows inline error without closing the dialog.
                page.locator("dialog.version input[name=at]").fill("bad-time")
                (submit.tap() if width == "narrow" else submit.click())
                out.locator(".warn:has-text('시각 형식')").wait_for()

                # Expand append-only history list and verify rollback record is distinct from original v1.
                summary = page.locator("dialog.version .ver-history > summary")
                self.assertIn("배포 이력 3건", summary.inner_text())
                (summary.tap() if width == "narrow" else summary.click())
                self.assertEqual(page.locator("dialog.version .ver-entry").count(), 3)
                self.check_dialog_fit(page)

                close = page.locator("dialog.version .buttons button", has_text="닫기")
                (close.tap() if width == "narrow" else close.click())
                page.wait_for_selector("dialog", state="hidden")
                self.assertEqual(page.evaluate("__refused"), [])
                self.assertEqual(self.broken, [])


class VersionScreenWebkit(VersionScreen):
    engine = "webkit"


class VersionScreenUnknown(VersionScreen):
    declared = False

    test_version_dialog_declared_lookup_and_history = None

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


if __name__ == "__main__":
    unittest.main()
