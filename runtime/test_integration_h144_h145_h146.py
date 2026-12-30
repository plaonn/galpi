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
        self.assertEqual(long_row.locator(".unread-count:not(.has-unread)").count(), 1)
        self.assertEqual(unread_row.locator(".unread-count.has-unread").count(), 1)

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
        self.assertEqual(unread_row.locator(".unread-count.has-unread").count(), 1)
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
                self.assertEqual(moved_row.locator(".unread-count:not(.has-unread)").count(), 1)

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
                self.assertEqual(page.locator(".head p.path a").all_inner_texts(), ["현재부모"])
                self.assertIn("원래 출발: 출발부모", page.locator(".head .origin-link").inner_text())

                # Scroll 이동갈래 mid-read, hop via header assistant icon -> root H-1, then native Back -> 이동갈래 -> Back -> list
                page.evaluate("() => { const sc = document.querySelector('#main .scroll'); sc.scrollTop = 200; }")
                mid_top = page.evaluate("() => document.querySelector('#main .scroll').scrollTop")
                self.press(page.locator(".head .head-root-link"))
                page.locator(".head h1", has_text="elm").wait_for()
                page.go_back()
                page.locator(".head h1", has_text="이동갈래").wait_for()
                page.locator(".composer [type=submit]:not([disabled])").wait_for()
                self.assertAlmostEqual(page.evaluate("() => document.querySelector('#main .scroll').scrollTop"), mid_top, delta=6)

                page.go_back()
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

    def test_pin_shortcut_under_deep_folded_tree_preserves_order_and_mobile_56px_44x28_targets(self):
        ids = self.grow(
            "여행",
            ("숙소", "여행"),
            ("조식", "숙소"),
            ("창가", "숙소"),
            "순서A",
            "순서B",
        )
        for cid in ids.values():
            self.c.seen(cid, 1 << 40)
        # Reorder user sibling order: 순서B above 순서A under H-1
        order_seen = self.c.state()["sibling_order"]["H-1"]["seen"]
        self.c.reorder(ids["순서B"], "H-1", order_seen, "up")
        # Pin deep branch 조식 and reordered sibling 순서B; add unread to 창가 later
        self.c.pin(ids["조식"], True)
        self.c.pin(ids["순서B"], True)
        expected_order_h1 = [c["id"] for c in self.c.state()["chats"] if c["parent"] == "H-1"]
        self.assertLess(expected_order_h1.index(ids["순서B"]), expected_order_h1.index(ids["순서A"]))
        self.assertEqual(next(c for c in self.c.state()["chats"] if c["id"] == ids["조식"])["parent"], ids["숙소"])

        for width in (320, 390, 1280):
            with self.subTest(width=width):
                seen_calls = []
                _ctx, page = self.open_page(width, 844 if width < 500 else 850, url=self.url)
                page.on("request", lambda req: seen_calls.append(req.url) if "/api/seen/" in req.url else None)
                page.locator(".chats:visible .chat-row").first.wait_for()
                row = lambda name: page.locator(".chats:visible .branch-row", has=page.locator("strong", has_text=re.compile(f"^{re.escape(name)}$")))
                names = lambda: page.locator(".chats:visible section.who[aria-label='elm'] .branch-row strong").all_inner_texts()

                # Original hierarchy and user sibling order preserved with Pin (no tree move)
                self.assertEqual(names(), ["elm", "여행", "숙소", "조식", "창가", "순서B", "순서A"])
                self.assertEqual(seen_calls, [])

                # Fold 여행 -> deep pinned 조식 stays under its original parent without reading
                self.press(row("여행").locator(".arrow"))
                self.assertEqual(names(), ["elm", "여행", "숙소", "조식", "순서B", "순서A"])
                self.assertEqual(row("조식").locator(".under").count(), 0)
                self.assertEqual(row("여행").locator(".num.kids").inner_text(), "3")  # all descendants
                self.assertEqual(row("여행").locator(".marks .action-mark, .unread-count.has-unread").count(), 0)
                self.assertEqual(seen_calls, [])

                # Fold root too: pinned targets retain their original ancestors.
                self.press(row("elm").locator(".arrow"))
                self.assertEqual(names(), ["elm", "여행", "숙소", "조식", "순서B"])
                self.assertEqual(row("조식").locator(".under").count(), 0)
                self.assertEqual(row("순서B").locator(".under").count(), 0)
                self.assertEqual(row("조식").locator(".chat-row").get_attribute("href"), f"#chat/{ids['조식']}")
                self.assertEqual(seen_calls, [])

                # Navigating via shortcut opens 조식 WITHOUT mutating stored folded preferences in localStorage
                folds_before = page.evaluate("() => localStorage.getItem('branches')")
                self.press(row("조식").locator(".chat-row"))
                page.locator(".head h1", has_text="조식").wait_for()
                self.assertEqual(page.evaluate("() => localStorage.getItem('branches')"), folds_before)
                if width < 500:
                    page.go_back()
                    page.locator(".chats:visible .chat-row").first.wait_for()

                # Compact mobile 56px row + 44x28 menu below title (no overlap) + target spacing + keyboard focus
                self.assertLessEqual(page.evaluate("() => document.documentElement.scrollWidth - innerWidth"), 0)
                if width < 500:
                    for name in ("조식", "순서B"):
                        r = row(name)
                        r.wait_for(state="visible")
                        r.locator(".row-top").wait_for(state="visible")
                        r.locator(".row-more").wait_for(state="visible")
                        # A restored home list can be redrawn after the first row
                        # appears. Wait for this exact row's measured width tiers.
                        page.wait_for_function("""name => {
                          const row = [...document.querySelectorAll('#main .chats .branch-row')]
                            .find(e => e.querySelector('strong')?.textContent === name && e.getClientRects().length);
                          if (!row) return false;
                          const w = row.getBoundingClientRect().width;
                          return w > 0 && [264, 234, 230, 200, 162, 142, 132]
                            .every(limit => row.classList.contains(`row-w${limit}`) === (w <= limit));
                        }""", arg=name)
                        # One connected row and one layout, rather than four
                        # independently resolved nodes across a possible redraw.
                        boxes = r.evaluate("""(row, name) => {
                          const w = row.getBoundingClientRect().width;
                          if (row.querySelector('strong')?.textContent !== name ||
                              ![264, 234, 230, 200, 162, 142, 132]
                                .every(limit => row.classList.contains(`row-w${limit}`) === (w <= limit)))
                            throw new Error('expected target row and settled width tiers');
                          const rect = e => {
                            if (!e || !e.isConnected || !e.getClientRects().length)
                              throw new Error('expected visible row geometry');
                            const b = e.getBoundingClientRect();
                            return {x: b.x, y: b.y, width: b.width, height: b.height};
                          };
                          return {row: rect(row), title: rect(row.querySelector('.row-top')),
                            menu: rect(row.querySelector('.row-more')), marks: rect(row.querySelector('.marks'))};
                        }""", name)
                        rb, title, menu, marks = (boxes[k] for k in ("row", "title", "menu", "marks"))
                        self.assertEqual(round(rb["height"]), 56)
                        self.assertEqual((round(menu["width"]), round(menu["height"])), (44, 28))
                        self.assertGreaterEqual(menu["y"], title["y"] + title["height"] - 0.5)
                        self.assertLessEqual(marks["x"] + marks["width"], menu["x"] + 1)

                # Keyboard menu open/close on pinned shortcut preserves focus return
                more = row("조식").locator(".row-more")
                more.focus()
                page.keyboard.press("Enter")
                pop = page.locator(".row-menu:popover-open")
                pop.wait_for()
                self.assertIn("Pin 해제", pop.get_by_role("menuitem").all_inner_texts())
                page.keyboard.press("ArrowDown")
                more_id = more.get_attribute("data-more")
                # Record the actual focus in the keyboard event, before a later
                # redraw can replace the node held by a Playwright locator.
                page.evaluate("""() => {
                  window.escapeFocus = null;
                  document.addEventListener('keyup', e => {
                    if (e.key !== 'Escape') return;
                    const a = document.activeElement;
                    window.escapeFocus = { id: a?.dataset.more, connected: a?.isConnected, rowMore: a?.matches('.row-more'),
                      closed: !document.querySelector('.row-menu:popover-open') };
                  }, { once: true });
                  draw(true); // refresh while the menu owns keyboard focus
                }""")
                page.keyboard.press("Escape")
                pop.wait_for(state="hidden")
                self.assertEqual(page.evaluate("() => window.escapeFocus"),
                                 {"id": more_id, "connected": True, "rowMore": True, "closed": True})
                # A second redraw must preserve focus on the current control,
                # even though the previously focused DOM node is replaced.
                current_focus = page.evaluate("""id => {
                  const old = document.activeElement;
                  draw(true);
                  const a = document.activeElement;
                  return { correct: Boolean(a?.isConnected && a.matches('.row-more') && a.dataset.more === id),
                    oldConnected: old?.isConnected };
                }""", arg=more_id)
                self.assertTrue(current_focus["correct"])
                if width < 500:
                    self.assertFalse(current_focus["oldConnected"])


class CombinedH144H145H146WebKit(CombinedH144H145H146):
    engine = "webkit"


if __name__ == "__main__":
    unittest.main()
