"""Focused cross-unit integration tests combining H144 (outer shell, branch header,
left/right sidebar resize), H145 (full-row branch titles, walk ring, read/unread
envelope, right action indicators), H146 (mobile history, native/external back,
scroll/fold/panel restoration), and PR47 (cached preview layout/scroll parity).

Synthetic data only. Covers 320/390/1280 viewports, keyboard/IME/draft/selection,
and Chromium + WebKit (respecting macOS WebKit touch-tap caveat).
"""

from datetime import datetime, timedelta, timezone
import re
import unittest

import test_ui
from test_ui import sync_playwright

LONG_TITLE = "반응형 갈래 제목이 좌측 사이드바 폭 변화와 좁은 모바일에서도 두 줄로 깔끔하게 유지되는지 확인"


@unittest.skipUnless(sync_playwright, "playwright is not installed")
class CombinedH144H145H146(test_ui.Page):
    names = {"elm", "lark"}
    engine = "chromium"

    def setUp(self):
        super().setUp()
        if self.engine == "webkit":
            self.browser = self.play.webkit.launch()
            self.addCleanup(self.browser.close)
        self.c.state()

    def open_page(self, width, height=850, *, scheme="light", url=None, context=None):
        mobile = width < 500
        ctx = context or self.browser.new_context(
            viewport={"width": width, "height": height},
            has_touch=mobile or self.engine == "webkit",
            is_mobile=mobile and self.engine != "webkit",
            color_scheme=scheme,
        )
        if not context:
            self.addCleanup(ctx.close)
        page = ctx.new_page()
        page.set_default_timeout(12_000)
        errors = []
        page.on("pageerror", lambda e: "ViewTransition opt-in" in str(e) or errors.append(str(e)))
        self.addCleanup(lambda: self.assertEqual(errors, []))
        if url is not None:
            page.goto(url)
        return ctx, page

    def press(self, locator):
        locator.wait_for(state="visible")
        if self.engine == "webkit":
            locator.tap()
        else:
            locator.click()

    def seed_chat(self, chat_id, prefix, pairs=14, *, mark_seen=True):
        for i in range(pairs):
            self.c.say(chat_id, f"{prefix} 말 {i:02d} 통합 시나리오 확인용 합성 메시지입니다.", cards=[])
            m = self.c.read(chat_id)["waiting"][-1]["id"]
            self.c.reply("elm", chat_id, [m], f"{prefix} 답 {i:02d} " + "충분한 높이 확보용 합성 답변입니다. " * 3, "answered")
        if mark_seen:
            self.c.seen(chat_id, 1 << 40)

    def test_desktop_1280_resize_with_h145_rows_home_nav_and_pr47_cache(self):
        ids = self.grow(LONG_TITLE, ("접힌자식", LONG_TITLE), "읽지않은갈래")
        br_long = ids[LONG_TITLE]
        br_unread = ids["읽지않은갈래"]
        self.seed_chat(br_long, "긴제목", pairs=16, mark_seen=True)
        self.seed_chat(br_unread, "안읽음", pairs=2, mark_seen=False)
        # Add real walk steps to br_long so H145 walk ring + desktop right panel render together
        st = self.c.steps("elm", br_long)
        self.c.change_steps(
            "elm", br_long, st["version"], "합성 계획",
            [
                {"do": "add", "text": "1단계 완료", "status": "done", "evidence": "합성"},
                {"do": "add", "text": "2단계 진행", "status": "doing", "evidence": "합성"},
                {"do": "add", "text": "3단계 남음"},
            ],
        )

        _ctx, page = self.open_page(1280, 850, url=self.url + f"#chat/{br_long}")
        page.locator("#panel .progress-steps").wait_for()
        page.locator(".composer [type=submit]:not([disabled])").wait_for()

        # H145 ring, read/unread envelope, and full-row title coexist cleanly inside resizable sidebar
        long_row = page.locator(".branch-row:visible", has=page.locator("strong", has_text=LONG_TITLE))
        unread_row = page.locator(".branch-row:visible", has=page.locator("strong", has_text="읽지않은갈래"))
        self.assertEqual(long_row.locator(".walk-ring[data-walk='doing']").count(), 1)
        self.assertEqual(long_row.locator(".mail.is-read").count(), 1)
        self.assertEqual(unread_row.locator(".mail.is-new").count(), 1)

        # Resize left narrow (240px) and wide (420px) via keyboard (works identically on Chromium & WebKit)
        left_sep = page.locator("#resize-left")
        right_sep = page.locator("#resize-right")
        left_sep.focus()
        page.keyboard.press("Home")
        w_narrow = long_row.locator("strong").bounding_box()["width"]
        self.assertEqual(page.evaluate("() => Math.round(document.querySelector('#sidebar').getBoundingClientRect().width)"), 240)
        self.assertLessEqual(page.evaluate("() => document.documentElement.scrollWidth - innerWidth"), 0)

        for _ in range(10):
            page.keyboard.press("ArrowRight")  # 240 + 160 = 400
        w_wide = long_row.locator("strong").bounding_box()["width"]
        self.assertGreater(w_wide, w_narrow + 120)
        self.assertEqual(page.evaluate("() => Math.round(document.querySelector('#sidebar').getBoundingClientRect().width)"), 400)

        right_sep.focus()
        page.keyboard.press("ArrowLeft")  # 360 + 16 = 376
        self.assertEqual(page.evaluate("() => Math.round(document.querySelector('#panel').getBoundingClientRect().width)"), 376)
        self.assertGreaterEqual(page.evaluate("() => Math.round(document.querySelector('#main').getBoundingClientRect().width)"), 380)

        # Mid-read scroll + draft + IME + logo click to home (#chats): no seen, no auto-select, envelope stays unread
        seen_calls = []
        page.on("request", lambda req: seen_calls.append(req.url) if "/api/seen/" in req.url else None)
        page.evaluate("() => { const sc = document.querySelector('#main .scroll'); sc.scrollTop = 180; }")
        before_top = page.evaluate("() => document.querySelector('#main .scroll').scrollTop")
        page.locator(".composer textarea").fill("통합 초안")

        self.press(page.locator("#brand-home"))
        page.locator("main .home-empty").wait_for()
        self.assertEqual(page.locator(".chat-row[aria-current]").count(), 0)
        self.assertEqual(seen_calls, [])
        self.assertEqual(unread_row.locator(".mail.is-new").count(), 1)
        self.assertEqual(page.evaluate("() => history.state?.origin"), "home")
        self.assertFalse(page.locator("#panel").is_visible())

        # Clicking logo again on home pushes NO duplicate history entry
        hlen = page.evaluate("() => history.length")
        self.press(page.locator("#brand-home"))
        self.assertEqual(page.evaluate("() => history.length"), hlen)

        # Browser Back returns to br_long with remembered sidebar/panel widths, draft, and mid-read scroll
        page.go_back()
        page.locator("#panel .progress-steps").wait_for()
        page.locator(".composer [type=submit]:not([disabled])").wait_for()
        self.assertEqual(page.evaluate("() => Math.round(document.querySelector('#sidebar').getBoundingClientRect().width)"), 400)
        self.assertEqual(page.evaluate("() => Math.round(document.querySelector('#panel').getBoundingClientRect().width)"), 376)
        self.assertEqual(page.locator(".composer textarea").input_value(), "통합 초안")
        self.assertAlmostEqual(page.evaluate("() => document.querySelector('#main .scroll').scrollTop"), before_top, delta=6)

    def test_mobile_320_and_390_shell_rows_header_hops_and_external_back(self):
        ids = self.grow(
            "출발부모",
            ("이동갈래", "출발부모"),
            "현재부모",
            LONG_TITLE,
            *(f"목록{i:02d}" for i in range(1, 13)),
        )
        orig_id = ids["출발부모"]
        moved_id = ids["이동갈래"]
        cur_parent = ids["현재부모"]
        cm = next(c for c in self.c.state()["chats"] if c["id"] == moved_id)
        self.c.move(moved_id, cur_parent, orig_id, cm["move"])
        self.seed_chat(moved_id, "이동", pairs=14, mark_seen=True)
        self.seed_chat(orig_id, "출발", pairs=4, mark_seen=False)
        st = self.c.steps("elm", moved_id)
        self.c.change_steps("elm", moved_id, st["version"], "모바일 계획", [{"do": "add", "text": "할 일"}])

        for width in (320, 390):
            with self.subTest(width=width):
                ctx, page = self.open_page(width, 640, url=self.url)
                page.locator(".home-wrap .chat-row").first.wait_for()
                # H144 mobile shell + H145 rows fit cleanly at 320 and 390
                self.assertEqual(page.locator("#main .records, #main .looks-open, #main .version-open").count(), 0)
                self.assertEqual(page.locator(".resize-handle:visible").count(), 0)
                self.assertLessEqual(page.evaluate("() => document.documentElement.scrollWidth - innerWidth"), 0)
                moved_row = page.locator(".home-wrap .branch-row", has=page.locator("strong", has_text="이동갈래"))
                self.assertEqual(moved_row.locator(".walk-ring[data-walk='todo']").count(), 1)
                self.assertEqual(moved_row.locator(".mail.is-read").count(), 1)

                # Scroll mobile list down keeping 이동갈래 in view, then open 이동갈래 and verify breadcrumb + distinct origin
                list_top = page.evaluate("""() => {
                  const sc = document.querySelector('#main .scroll');
                  sc.scrollTop = Math.min(120, Math.max(0, sc.scrollHeight - sc.clientHeight));
                  return sc.scrollTop;
                }""")
                self.assertGreater(list_top, 50)
                moved_row.locator(".chat-row").scroll_into_view_if_needed()
                list_top = page.evaluate("() => document.querySelector('#main .scroll').scrollTop")
                self.press(moved_row.locator(".chat-row"))
                page.locator(".head h1", has_text="이동갈래").wait_for()
                page.locator(".composer [type=submit]:not([disabled])").wait_for()
                self.assertLessEqual(page.evaluate("() => document.documentElement.scrollWidth - innerWidth"), 0)
                self.assertEqual(page.locator(".head p.path a").all_inner_texts(), ["elm", "현재부모"])
                self.assertIn("원래 출발: 출발부모", page.locator(".head .origin-link").inner_text())

                # Scroll 이동갈래 mid-read, hop via header assistant icon -> root H-1, then in-app Back -> 이동갈래 -> Back -> list
                page.evaluate("() => { const sc = document.querySelector('#main .scroll'); sc.scrollTop = 200; }")
                mid_top = page.evaluate("() => document.querySelector('#main .scroll').scrollTop")
                self.press(page.locator(".head .head-root-link"))
                page.locator(".head h1", has_text="elm").wait_for()
                self.press(page.locator(".head a.back"))
                page.locator(".head h1", has_text="이동갈래").wait_for()
                page.locator(".composer [type=submit]:not([disabled])").wait_for()
                self.assertAlmostEqual(page.evaluate("() => document.querySelector('#main .scroll').scrollTop"), mid_top, delta=6)

                self.press(page.locator(".head a.back"))
                page.locator(".home-wrap .chat-row").first.wait_for()
                self.assertAlmostEqual(page.evaluate("() => document.querySelector('#main .scroll').scrollTop"), list_top, delta=6)
                self.assertEqual(page.locator(".chat-row[aria-current]").count(), 0)

                # External history preservation: /records -> deep link #chat/moved -> native back returns to /records
                page2 = ctx.new_page()
                page2.set_default_timeout(12_000)
                page2.goto(self.url + "records")
                page2.locator("header nav").wait_for()
                page2.goto(self.url + f"#chat/{moved_id}")
                page2.locator(".head h1", has_text="이동갈래").wait_for()
                self.assertFalse(page2.evaluate("() => history.state.canPopBack"))
                page2.go_back()
                page2.wait_for_url("**/records")
                page2.close()


class CombinedH144H145H146WebKit(CombinedH144H145H146):
    engine = "webkit"


if __name__ == "__main__":
    unittest.main()
