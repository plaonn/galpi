"""Mobile navigation, structured history entries, and scroll/fold/panel restoration.
Synthetic data only. Covers 320/390 mobile viewports across Chromium and WebKit,
plus desktop unchanged semantics and PR47 scroll DOM reuse."""

from datetime import datetime, timedelta, timezone
import unittest

import test_ui
from test_ui import sync_playwright


@unittest.skipUnless(sync_playwright, "playwright is not installed")
class MobileNav(test_ui.Page):
    names = {"elm"}
    engine = "chromium"

    def setUp(self):
        super().setUp()
        if self.engine == "webkit":
            self.browser = self.play.webkit.launch()
            self.addCleanup(self.browser.close)
        self.c.state()

    def open_page(self, width=390, height=700, url=None, context=None):
        ctx = context or self.browser.new_context(
            viewport={"width": width, "height": height},
            has_touch=width < 500,
            is_mobile=width < 500 and self.engine != "webkit",
        )
        page = ctx.new_page()
        page.set_default_timeout(15000)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        self.addCleanup(lambda: self.assertEqual(errors, []))
        if url is not None:
            page.goto(url)
        return page

    def press(self, locator, mobile=True):
        """Real tap on touch WebKit contexts (avoids macOS WebKit mouse hit-test bug); click on Chromium."""
        locator.wait_for(state="visible")
        if self.engine == "webkit":
            locator.tap()
        else:
            locator.click()

    def live_chat(self, page):
        page.locator("#main .scroll.early").wait_for(state="detached")
        page.locator(".composer [type=submit]:not([disabled])").wait_for()

    def seed_messages(self, chat_id, prefix, pairs=14):
        ids = []
        for i in range(pairs):
            self.c.say(chat_id, f"{prefix} 질문 {i}: 모바일 스크롤 앵커 테스트용 문장입니다.", cards=[])
            m = self.c.read(chat_id)["waiting"][-1]["id"]
            ids.append(m)
            self.c.reply(
                "elm",
                chat_id,
                [m],
                f"{prefix} 답장 {i}: " + ("길이를 확보하기 위한 합성 본문입니다. " * 4),
                "answered",
            )
        self.c.seen(chat_id, 1 << 40)
        return ids

    def capture_anchor(self, page):
        return page.evaluate(
            """() => {
              const sc = document.querySelector('#main .scroll');
              const boxRect = sc.getBoundingClientRect();
              for (const el of sc.querySelectorAll('[data-message]')) {
                const r = el.getBoundingClientRect();
                if (r.bottom > boxRect.top + 1) {
                  return { id: el.dataset.message, offset: r.top - boxRect.top, scrollTop: sc.scrollTop };
                }
              }
              return null;
            }"""
        )

    def offset_of(self, page, msg_id):
        return page.evaluate(
            """(id) => {
              const sc = document.querySelector('#main .scroll');
              const el = sc.querySelector(`[data-message="${CSS.escape(String(id))}"]`);
              if (!el) return null;
              return el.getBoundingClientRect().top - sc.getBoundingClientRect().top;
            }""",
            str(msg_id),
        )

    def test_list_to_branch_and_back_restores_scroll_fold_and_panel_state(self):
        # Build enough branches (including nested children + a stalled task + a my-turn question)
        # so the mobile list scrolls vertically and has foldable arrows, turn panel, and diag panel.
        branches = self.grow(
            "상위묶음",
            ("하위하나", "상위묶음"),
            ("하위둘", "상위묶음"),
            "갈래01", "갈래02", "갈래03", "갈래04", "갈래05",
            "갈래06", "갈래07", "갈래08", "갈래09", "갈래10",
            "갈래11", "갈래12", "목표갈래",
        )
        # Seed a my-turn review item and a stalled task so both turn-assist and diag render on mobile list.
        self.take("지연된 일", hours=-2)
        self.result("검수할 일", "합성 완료 결과", judged=True)

        target_id = branches["목표갈래"]
        parent_id = branches["상위묶음"]
        self.seed_messages(target_id, "목표", pairs=4)

        for width in (320, 390):
            with self.subTest(width=width, engine=self.engine):
                page = self.open_page(width=width, height=560, url=self.url)
                page.locator(".home-wrap .chat-row").first.wait_for()

                # Initial history entry explicitly marks direct list origin
                st0 = page.evaluate("() => history.state")
                self.assertEqual(st0["galpiNav"], 1)
                self.assertEqual(st0["type"], "list")
                self.assertEqual(st0["origin"], "direct")
                self.assertFalse(st0["canPopBack"])

                # Fold parent branch arrow, fold My Turn panel, and open Diagnostics section
                self.press(page.locator(f'.home-wrap [data-fold="{parent_id}"]'))
                page.wait_for_function(
                    "(id) => document.querySelector(`.home-wrap [data-fold=\"${id}\"]`)?.getAttribute('aria-expanded') === 'false'",
                    arg=parent_id,
                )
                turn_toggle = page.locator(".home-wrap .turn-mobile .turn-toggle")
                if turn_toggle.count():
                    self.press(turn_toggle)
                    page.locator(".home-wrap .turn-mobile.is-folded").wait_for()
                self.press(page.locator(".home-wrap .diag-fold > summary"))
                page.wait_for_function("() => document.querySelector('.home-wrap .diag-fold')?.open === true")

                # Scroll the mobile list down to bring target branch into view (without Playwright auto-scrolling during click)
                scrolled = page.evaluate(
                    """(id) => {
                      const sc = document.querySelector('#main .scroll');
                      const row = sc.querySelector(`.chat-row[href="#chat/${id}"]`);
                      if (row) row.scrollIntoView({ block: 'center' });
                      return sc.scrollTop;
                    }""",
                    target_id,
                )
                self.assertGreater(scrolled, 80)

                hist_before = page.evaluate("() => history.length")
                self.press(page.locator(f'.home-wrap .chat-row[href="#chat/{target_id}"]'))
                page.locator(".head h1", has_text="목표갈래").wait_for()
                self.live_chat(page)

                st1 = page.evaluate("() => history.state")
                self.assertEqual(st1["type"], "chat")
                self.assertEqual(st1["origin"], "list")
                self.assertTrue(st1["canPopBack"])
                self.assertEqual(page.evaluate("() => history.length"), hist_before + 1)

                # Native back pops history (no fake duplicate #chats entry) and restores scroll + folds + panels
                page.go_back()
                page.locator(".home-wrap .chat-row").first.wait_for()
                self.assertEqual(page.evaluate("() => history.length"), hist_before + 1)
                self.assertEqual(page.evaluate("() => history.state.entryId"), st0["entryId"])
                restored_scroll = page.evaluate("() => document.querySelector('#main .scroll').scrollTop")
                self.assertAlmostEqual(restored_scroll, scrolled, delta=4)
                self.assertEqual(
                    page.locator(f'.home-wrap [data-fold="{parent_id}"]').get_attribute("aria-expanded"),
                    "false",
                )
                if turn_toggle.count():
                    self.assertTrue(page.locator(".home-wrap .turn-mobile.is-folded").is_visible())
                self.assertTrue(page.evaluate("() => document.querySelector('.home-wrap .diag-fold')?.open === true"))

                # Select again and test header list-toggle overlay preserves scroll/fold/panel without pushing history
                self.press(page.locator(f'.home-wrap .chat-row[href="#chat/{target_id}"]'))
                page.locator(".head h1", has_text="목표갈래").wait_for()
                self.live_chat(page)
                hist_in_chat = page.evaluate("() => history.length")
                self.press(page.locator(".head .list-toggle"))
                page.locator("body.mobile-list-open #sidebar .chat-row").first.wait_for()
                self.assertEqual(page.evaluate("() => history.length"), hist_in_chat)
                self.assertEqual(page.evaluate("() => location.hash"), f"#chat/{target_id}")
                self.assertGreater(
                    page.evaluate("() => document.querySelector('#sidebar').scrollTop"),
                    80,
                )
                self.assertEqual(
                    page.locator(f'#sidebar [data-fold="{parent_id}"]').get_attribute("aria-expanded"),
                    "false",
                )
                # Tapping same branch closes overlay without navigation or history push
                self.press(page.locator(f'#sidebar .chat-row[href="#chat/{target_id}"]'))
                page.locator("body.mobile-list-open").wait_for(state="detached")
                self.assertEqual(page.evaluate("() => history.length"), hist_in_chat)
                self.assertEqual(page.evaluate("() => location.hash"), f"#chat/{target_id}")
                # Browser native back still returns to initial #chats and restores scroll
                page.go_back()
                page.locator(".home-wrap .chat-row").first.wait_for()
                self.assertAlmostEqual(
                    page.evaluate("() => document.querySelector('#main .scroll').scrollTop"),
                    scrolled,
                    delta=4,
                )

    def test_multi_hop_in_chat_links_parent_links_and_anchor_after_new_messages(self):
        # Create A (parent) with many messages, branch B from a message in A, and branch C from B
        branch_a = self.below("H-1", "갈래A")
        a_msgs = self.seed_messages(branch_a, "A대화", pairs=16)
        # Branch B from a mid message of A so A contains a real beganLine link to B and B has a parent pathTo link to A
        mid_msg = a_msgs[8]
        branch_b = self.c.start("elm", message=mid_msg, title="갈래B")["id"]
        b_msgs = self.seed_messages(branch_b, "B대화", pairs=10)
        branch_c = self.c.start("elm", message=b_msgs[4], title="갈래C")["id"]
        self.seed_messages(branch_c, "C대화", pairs=4)

        for width in (320, 390):
            with self.subTest(width=width, engine=self.engine):
                page = self.open_page(width=width, height=640, url=self.url)
                page.locator(".home-wrap .chat-row").first.wait_for()

                # List -> A
                self.press(page.locator(f'.home-wrap .chat-row[href="#chat/{branch_a}"]'))
                page.locator(".head h1", has_text="갈래A").wait_for()
                self.live_chat(page)

                # Scroll A to mid-conversation where beganLine link to B lives, and record exact anchor
                page.evaluate(
                    """(bId) => {
                      const sc = document.querySelector('#main .scroll');
                      const link = sc.querySelector(`a[href="#chat/${bId}"]`);
                      if (link) link.scrollIntoView({ block: 'center' });
                      else sc.scrollTop = Math.floor(sc.scrollHeight * 0.4);
                    }""",
                    branch_b,
                )
                page.wait_for_timeout(80)
                anchor_a = self.capture_anchor(page)
                self.assertIsNotNone(anchor_a)
                self.assertGreater(anchor_a["scrollTop"], 40)

                # Hop 1: Link inside A -> B
                self.press(page.locator(f'#main .scroll a[href="#chat/{branch_b}"]').first)
                page.locator(".head h1", has_text="갈래B").wait_for()
                self.live_chat(page)
                st_b = page.evaluate("() => history.state")
                self.assertEqual(st_b["origin"], "chat")
                self.assertEqual(st_b["type"], "chat")
                self.assertTrue(st_b["canPopBack"])

                # Scroll B to mid-read anchor, then Hop 2: link inside B -> C
                page.evaluate(
                    """(cId) => {
                      const sc = document.querySelector('#main .scroll');
                      const link = sc.querySelector(`a[href="#chat/${cId}"]`);
                      if (link) link.scrollIntoView({ block: 'center' });
                    }""",
                    branch_c,
                )
                page.wait_for_timeout(80)
                anchor_b = self.capture_anchor(page)

                self.press(page.locator(f'#main .scroll a[href="#chat/{branch_c}"]').first)
                page.locator(".head h1", has_text="갈래C").wait_for()
                self.live_chat(page)

                # Hop 3: Parent branch link (pathTo a.up) from C -> B (explicit new hop)
                self.press(page.locator(f'.head a.up[href="#chat/{branch_b}"]'))
                page.locator(".head h1", has_text="갈래B").wait_for()
                self.live_chat(page)

                # While away from A, add several long messages to A so its geometry changes significantly
                for k in range(4):
                    self.c.say(branch_a, f"추가 질문 {width}-{k}: " + ("길이가 변하는 새 메시지입니다. " * 4), cards=[])
                    nm = self.c.read(branch_a)["waiting"][-1]["id"]
                    self.c.reply("elm", branch_a, [nm], f"추가 답장 {width}-{k}: " + ("하단 지오메트리 변경 확인용. " * 6), "answered")

                # Back from parent-hop B -> C (native back)
                page.go_back()
                page.locator(".head h1", has_text="갈래C").wait_for()
                self.live_chat(page)

                # Back from C -> B (native back), verify B's anchor restored
                page.go_back()
                page.locator(".head h1", has_text="갈래B").wait_for()
                self.live_chat(page)
                self.assertAlmostEqual(self.offset_of(page, anchor_b["id"]), anchor_b["offset"], delta=3)

                # Back from B -> A with held GET to also verify PR47 scroll DOM node reuse on mobile back!
                held, holding = [], [True]
                page.route("**/api/chats/*", lambda r: held.append(r) if holding[0] and r.request.method == "GET" else r.continue_())
                page.go_back()
                page.locator("#main .scroll.early").wait_for()
                page.evaluate("() => { window.__mobileEarlyScroll = document.querySelector('#main .scroll'); }")

                # Release live response for A (which now has 8 extra messages!)
                holding[0] = False
                for r in held:
                    r.continue_()
                self.live_chat(page)
                page.locator(".messages .bubble", has_text=f"추가 답장 {width}-3").wait_for(state="attached")

                # Verify PR47 scroll container DOM reuse AND exact original message anchor offset!
                self.assertTrue(page.evaluate("() => window.__mobileEarlyScroll === document.querySelector('#main .scroll') && window.__mobileEarlyScroll.isConnected"))
                self.assertAlmostEqual(self.offset_of(page, anchor_a["id"]), anchor_a["offset"], delta=3)

                # Another native back from A -> List
                page.go_back()
                page.locator(".home-wrap .chat-row").first.wait_for()
                self.assertEqual(page.evaluate("() => history.state.type"), "list")
                self.assertFalse(page.evaluate("() => history.state.canPopBack"))

    def test_direct_deep_link_in_app_back_to_list_and_browser_back_honors_external_history(self):
        branch_a = self.below("H-1", "직접링크갈래")
        a_msgs = self.seed_messages(branch_a, "직접", pairs=12)
        target_msg = a_msgs[3]

        page = self.open_page(width=390, height=640)
        # Visit a real separate document first (/records) to represent external history before Galpi deep link
        page.goto(self.url + "records")
        page.wait_for_load_state("domcontentloaded")
        external_url = page.url

        # Direct deep link with message target hash
        page.goto(f"{self.url}#chat/{branch_a}/{target_msg}")
        page.locator(".head h1", has_text="직접링크갈래").wait_for()
        self.live_chat(page)

        st = page.evaluate("() => history.state")
        self.assertEqual(st["origin"], "direct")
        self.assertEqual(st["type"], "chat")
        self.assertFalse(st["canPopBack"])

        # Browser native back MUST honor external history (/records), not a fake #chats entry
        page.go_back()
        page.wait_for_function("(u) => location.href === u", arg=external_url)
        self.assertEqual(page.url, external_url)

        # Open direct deep link again; header left opens list overlay WITHOUT pushing fake #chats entry
        branch_b = self.below("H-1", "직접링크후속")
        self.seed_messages(branch_b, "후속", pairs=2)
        page.goto(f"{self.url}#chat/{branch_a}/{target_msg}")
        page.locator(".head h1", has_text="직접링크갈래").wait_for()
        self.live_chat(page)
        self.assertFalse(page.evaluate("() => history.state.canPopBack"))
        hist_direct = page.evaluate("() => history.length")

        self.press(page.locator(".head .list-toggle"))
        page.locator("body.mobile-list-open #sidebar .chat-row").first.wait_for()
        self.assertEqual(page.evaluate("() => history.length"), hist_direct)
        self.assertEqual(page.evaluate("() => location.hash"), f"#chat/{branch_a}/{target_msg}")

        # Native back while panel is open on direct deep link still honors external history (/records)
        page.go_back()
        page.wait_for_function("(u) => location.href === u", arg=external_url)
        self.assertEqual(page.url, external_url)

        # Direct deep link -> open list overlay -> pick DIFFERENT branch B -> pushes ONE genuine entry; back returns to A
        page.goto(f"{self.url}#chat/{branch_a}/{target_msg}")
        page.locator(".head h1", has_text="직접링크갈래").wait_for()
        self.live_chat(page)
        hist_len = page.evaluate("() => history.length")
        self.press(page.locator(".head .list-toggle"))
        page.locator("body.mobile-list-open #sidebar .chat-row").first.wait_for()
        self.press(page.locator(f'#sidebar .chat-row[href="#chat/{branch_b}"]'))
        page.locator("body.mobile-list-open").wait_for(state="detached")
        page.locator(".head h1", has_text="직접링크후속").wait_for()
        self.live_chat(page)
        self.assertEqual(page.evaluate("() => history.length"), hist_len + 1)
        self.assertTrue(page.evaluate("() => history.state.canPopBack"))
        page.go_back()
        page.locator(".head h1", has_text="직접링크갈래").wait_for()
        self.live_chat(page)

    def test_reload_multitab_no_duplicate_entries_bfcache_and_no_unintended_seen(self):
        branches = self.grow(
            "탭1", "탭2", "탭3", "탭4", "탭5", "탭6", "탭7",
            "탭8", "탭9", "탭10", "탭11", "탭12", "탭13", "탭14",
        )
        br_a = branches["탭10"]
        br_b = branches["탭2"]
        self.seed_messages(br_a, "리로드A", pairs=14)
        self.seed_messages(br_b, "리로드B", pairs=6)

        ctx = self.browser.new_context(
            viewport={"width": 390, "height": 580},
            has_touch=True,
            is_mobile=self.engine != "webkit",
        )
        page = self.open_page(width=390, height=580, url=self.url, context=ctx)
        page.locator(".home-wrap .chat-row").first.wait_for()

        # Clicking same destination (#chats while on /) must not push duplicate history entries
        h0 = page.evaluate("() => history.length")
        page.evaluate("() => window.galpiNav.goHome()")
        self.assertEqual(page.evaluate("() => history.length"), h0)

        # Scroll list, open A, scroll A to mid-read anchor
        list_top = page.evaluate(
            """() => {
              const sc = document.querySelector('#main .scroll');
              sc.scrollTop = Math.min(200, Math.max(0, sc.scrollHeight - sc.clientHeight));
              return sc.scrollTop;
            }"""
        )
        self.assertGreater(list_top, 50)
        self.press(page.locator(f'.home-wrap .chat-row[href="#chat/{br_a}"]'))
        page.locator(".head h1", has_text="탭10").wait_for()
        self.live_chat(page)

        page.evaluate("() => { const sc = document.querySelector('#main .scroll'); sc.scrollTop = Math.floor(sc.scrollHeight * 0.35); }")
        page.wait_for_timeout(80)
        anchor_a = self.capture_anchor(page)

        # Open Tab 2 in same context and navigate independently; Tab 1 state must remain isolated
        tab2 = self.open_page(width=390, height=580, url=f"{self.url}#chat/{br_b}", context=ctx)
        tab2.locator(".head h1", has_text="탭2").wait_for()
        self.live_chat(tab2)
        self.assertNotEqual(
            page.evaluate("() => history.state.tabId"),
            tab2.evaluate("() => history.state.tabId"),
        )
        tab2.close()

        # Reload Tab 1 on A -> anchor preserved AND canPopBack still true -> back restores list scroll!
        page.reload()
        page.locator(".head h1", has_text="탭10").wait_for()
        self.live_chat(page)
        self.assertTrue(page.evaluate("() => history.state.canPopBack"))
        self.assertAlmostEqual(self.offset_of(page, anchor_a["id"]), anchor_a["offset"], delta=3)

        page.go_back()
        page.locator(".home-wrap .chat-row").first.wait_for()
        self.assertAlmostEqual(
            page.evaluate("() => document.querySelector('#main .scroll').scrollTop"),
            list_top,
            delta=4,
        )

        # Unintended seen guard: add unread message in A, go List -> A -> B, then rapidly back through A to List
        # while GET /api/chats/A is held -> /api/seen/A MUST NOT be called!
        self.c.say(br_a, "미읽음 테스트", cards=[])
        wm = self.c.read(br_a)["waiting"][-1]["id"]
        self.c.reply("elm", br_a, [wm], "새 미읽음 답장", "answered")

        seen_calls = []
        page.on("request", lambda r: seen_calls.append(r.url.rsplit("/", 1)[1]) if "/api/seen/" in r.url else None)
        held_a = []
        hold_a = [False]
        page.route(
            f"**/api/chats/{br_a}*",
            lambda r: held_a.append(r) if hold_a[0] and r.request.method == "GET" else r.continue_(),
        )

        # Navigate List -> A (held) -> B -> rapid back -> back to List
        hold_a[0] = True
        self.press(page.locator(f'.home-wrap .chat-row[href="#chat/{br_a}"]'))
        page.wait_for_function("(h) => location.hash === h", arg=f"#chat/{br_a}")
        page.evaluate("(h) => { location.hash = h; }", f"#chat/{br_b}")
        page.locator(".head h1", has_text="탭2").wait_for()
        self.live_chat(page)
        seen_calls.clear()

        page.go_back()
        page.wait_for_function("(h) => location.hash === h", arg=f"#chat/{br_a}")
        page.go_back()
        page.locator(".home-wrap .chat-row").first.wait_for()

        hold_a[0] = False
        for r in held_a:
            r.continue_()
        page.wait_for_timeout(150)
        self.assertNotIn(br_a, seen_calls)

        # bfcache pageshow(persisted=true) keeps history state coherent and clears stale answers
        page.evaluate("() => dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true }))")
        page.wait_for_timeout(100)
        self.assertEqual(page.evaluate("() => history.state.type"), "list")

    def test_guards_drafts_ime_selection_pending_send_and_desktop_unchanged(self):
        br_a = self.below("H-1", "가드갈래A")
        br_b = self.below("H-1", "가드갈래B")
        self.seed_messages(br_a, "가드A", pairs=6)
        self.seed_messages(br_b, "가드B", pairs=4)

        page = self.open_page(width=390, height=640, url=self.url)
        page.locator(".home-wrap .chat-row").first.wait_for()
        self.press(page.locator(f'.home-wrap .chat-row[href="#chat/{br_a}"]'))
        page.locator(".head h1", has_text="가드갈래A").wait_for()
        self.live_chat(page)

        # Multiline draft + uncommitted IME composition text survives A -> B -> back to A
        box = page.locator(".composer textarea")
        self.press(box)
        box.fill("첫 줄 초안\n둘째 줄 ")
        page.evaluate(
            """() => {
              const ta = document.querySelector('.composer textarea');
              ta.focus();
              ta.dispatchEvent(new CompositionEvent('compositionstart', { bubbles: true, data: '' }));
              ta.value += '조합중';
              ta.dispatchEvent(new CompositionEvent('compositionupdate', { bubbles: true, data: '조합중' }));
            }"""
        )

        # Toggle mobile list overlay while IME composition is active: underlying draft/IME DOM stays intact!
        self.press(page.locator(".head .list-toggle"))
        page.locator("body.mobile-list-open #sidebar .chat-row").first.wait_for()
        self.press(page.locator("#mobile-list-close"))
        page.locator("body.mobile-list-open").wait_for(state="detached")
        self.assertEqual(page.locator(".composer textarea").input_value(), "첫 줄 초안\n둘째 줄 조합중")

        # Navigate A -> B via narrow shared route interface
        page.evaluate("(h) => window.galpiNav.navigate(h, { origin: 'chat' })", f"#chat/{br_b}")
        page.locator(".head h1", has_text="가드갈래B").wait_for()
        self.live_chat(page)

        # Native back to A: draft + IME text preserved!
        page.go_back()
        page.locator(".head h1", has_text="가드갈래A").wait_for()
        self.live_chat(page)
        self.assertEqual(page.locator(".composer textarea").input_value(), "첫 줄 초안\n둘째 줄 조합중")

        # Resize 760 -> 761 (unfold) -> 1280 (desktop) -> 760 (fold): no fake history entries, overlay auto-closes on unfold
        hist_before_resize = page.evaluate("() => history.length")
        page.set_viewport_size({"width": 760, "height": 640})
        page.wait_for_timeout(80)
        self.press(page.locator(".head .list-toggle"))
        page.locator("body.mobile-list-open #sidebar .chat-row").first.wait_for()
        page.set_viewport_size({"width": 761, "height": 640})
        page.locator("body.mobile-list-open").wait_for(state="detached")
        self.assertTrue(page.locator(".sidebar").is_visible())
        self.assertFalse(page.locator(".head .list-toggle").is_visible())
        self.assertEqual(page.evaluate("() => history.length"), hist_before_resize)

        page.set_viewport_size({"width": 1280, "height": 850})
        page.wait_for_timeout(80)
        self.assertEqual(page.evaluate("() => history.length"), hist_before_resize)
        self.assertTrue(page.locator(".sidebar").is_visible())
        self.assertFalse(page.locator(".head .list-toggle").is_visible())

        # Desktop click in sidebar still works cleanly
        self.press(page.locator(f'.sidebar .chat-row[href="#chat/{br_b}"]'), mobile=False)
        page.locator(".head h1", has_text="가드갈래B").wait_for()
        self.live_chat(page)
        page.go_back()
        page.locator(".head h1", has_text="가드갈래A").wait_for()
        self.live_chat(page)

        # Resize back to mobile (344 Fold folded): list-toggle is visible and native back returns to list
        page.set_viewport_size({"width": 344, "height": 640})
        page.wait_for_timeout(120)
        self.assertTrue(page.locator(".head .list-toggle").is_visible())
        page.go_back()
        page.locator(".home-wrap .chat-row").first.wait_for()

    def test_write_delayed_state_instant_list_panel_and_back_with_stale_action_guard(self):
        branches = self.grow(
            "쓰기01", "쓰기02", "쓰기03", "쓰기04", "쓰기05",
            "쓰기06", "쓰기07", "쓰기08", "쓰기09", "쓰기대상", "다른갈래",
        )
        br_a = branches["쓰기대상"]
        br_b = branches["다른갈래"]
        self.seed_messages(br_a, "쓰기A", pairs=3)
        self.seed_messages(br_b, "쓰기B", pairs=2)

        # Seed a real decision card in br_a so deciding triggers wrote += 1
        self.c.say(br_a, "방식을 골라야 해", cards=[])
        m = self.c.read(br_a)["waiting"][-1]["id"]
        task_id = self.c.reply(
            "elm", br_a, [m], "네", "taking", "배포 방식", "합성 완료",
            datetime.now(timezone.utc) + timedelta(hours=3),
        )["task"]["id"]
        self.c.propose("elm", task_id, "방식을 골라주세요", ["A안", "B안"], "", "이유")

        page = self.open_page(width=344, height=620, url=self.url)
        page.locator(".home-wrap .chat-row").first.wait_for()
        saved_scroll = page.evaluate(
            """(id) => {
              const sc = document.querySelector('#main .scroll');
              const row = sc.querySelector(`.chat-row[href="#chat/${id}"]`);
              if (row) row.scrollIntoView({ block: 'center' });
              return sc.scrollTop;
            }""",
            br_a,
        )
        self.assertGreater(saved_scroll, 40)

        self.press(page.locator(f'.home-wrap .chat-row[href="#chat/{br_a}"]'))
        page.locator(".head h1", has_text="쓰기대상").wait_for()
        self.live_chat(page)

        # Hold GET /api/state to simulate slow mobile RTT right after genuine card decision
        held_state, holding = [], [True]
        page.route("**/api/state", lambda r: held_state.append(r) if holding[0] and r.request.method == "GET" else r.continue_())

        self.press(page.locator(".decide .options button.option", has_text="A안").first)
        page.locator("#toast:not([hidden])").wait_for()

        # 1) Open mobile list panel immediately while GET /api/state is STILL held:
        #    instant render, preserved scroll, stale banner visible, stale turn-assist suppressed, branch nav usable!
        self.press(page.locator(".head .list-toggle"))
        page.locator("body.mobile-list-open #sidebar .chat-row").first.wait_for()
        self.assertTrue(page.locator("#sidebar-stale").is_visible())
        self.assertEqual(page.locator("#sidebar .turn-row").count(), 0)
        restored_top, max_top = page.evaluate(
            "() => { const s = document.querySelector('#sidebar'); return [s.scrollTop, Math.max(0, s.scrollHeight - s.clientHeight)]; }"
        )
        self.assertGreater(restored_top, 40)
        self.assertAlmostEqual(restored_top, min(saved_scroll, max_top), delta=4)

        # Branch navigation stays usable even while stale: tap different branch B -> closes panel & navigates!
        hist_before_b = page.evaluate("() => history.length")
        self.press(page.locator(f'#sidebar .chat-row[href="#chat/{br_b}"]'))
        page.locator("body.mobile-list-open").wait_for(state="detached")
        page.wait_for_function("(h) => location.hash === h", arg=f"#chat/{br_b}")
        self.assertEqual(page.evaluate("() => history.length"), hist_before_b + 1)

        # 2) Native back through A to initial #chats while GET /api/state is STILL held:
        #    must render #chats IMMEDIATELY (no frozen chat screen) with stale banner!
        page.go_back()
        page.wait_for_function("(h) => location.hash === h", arg=f"#chat/{br_a}")
        page.go_back()
        page.locator(".home-wrap .chat-row").first.wait_for(timeout=2000)
        self.assertTrue(page.locator(".home-wrap [data-stale-list='true']").is_visible())
        self.assertEqual(page.evaluate("() => document.body.dataset.screen"), "chats")

        # Release held GET /api/state -> stale banner disappears and live state settles
        holding[0] = False
        for r in list(held_state):
            r.continue_()
        held_state.clear()
        page.locator(".home-wrap [data-stale-list='true']").wait_for(state="detached")
        self.assertFalse(page.locator("#sidebar-stale").is_visible())

    def refresh_after_pending_state(self, page, release_old=False):
        # A refresh may borrow a state request begun before the test's server write.
        # Let that answer finish, then request a state made after the write.
        page.evaluate("async (release) => { if (release) queueMicrotask(window.releaseOld); while (lent) await lent.all; await refresh(true); }", release_old)

    def test_seen_guard_with_an_older_state_answer_in_flight(self):
        br = self.below("H-1", "늦은목록")
        self.seed_messages(br, "늦은목록", pairs=2)
        page = self.open_page(width=390, height=640, url=f"{self.url}#chat/{br}")
        self.live_chat(page)
        self.press(page.locator(".head .list-toggle"))
        page.locator("body.mobile-list-open #sidebar .chat-row").first.wait_for()
        calls = []
        page.on("request", lambda req: calls.append(req.url.rsplit("/", 1)[1]) if "/api/seen/" in req.url else None)
        # Take a real server snapshot, then hold it as the answer to a heard update.
        # Suppress automatic catch-up so it cannot hide the ordering under test.
        page.evaluate("async () => { window.oldState = await api('state'); heed = () => {}; }")
        before = self.c.show(br)["chat"]["read"]
        self.c.say(br, "이전 목록 뒤에 도착", cards=[])
        m = self.c.read(br)["waiting"][-1]["id"]
        self.c.reply("elm", br, [m], "가려진 새 답장", "answered")
        top = self.c.show(br)["messages"][-1]["id"]
        self.assertGreater(top, before)
        self.assertEqual(next(c for c in self.c.state()["chats"] if c["id"] == br)["unread"], 1)
        self.assertEqual(self.c.show(br)["chat"]["read"], before)
        self.assertNotIn(br, calls)
        page.evaluate("""() => {
          let release; const all = new Promise((r) => { release = r; });
          lent = { all, answered: answeredWrites, at: Date.now() };
          all.finally(() => { if (lent?.all === all) lent = null; });
          window.releaseOld = () => release(window.oldState);
        }""")
        self.refresh_after_pending_state(page, release_old=True)
        marker = page.locator(f'#sidebar .branch-row:has(.chat-row[href="#chat/{br}"]) .unread-count.has-unread')
        self.assertEqual(self.c.show(br)["chat"]["read"], before)
        self.assertNotIn(br, calls)
        self.assertTrue(marker.is_visible())
        with page.expect_response(lambda r: f"/api/seen/{br}" in r.url and r.request.method == "POST") as seen:
            self.press(page.locator(f'#sidebar .chat-row[href="#chat/{br}"]'))
        self.assertTrue(seen.value.ok)
        self.assertEqual(self.c.show(br)["chat"]["read"], top)
        self.assertEqual(next(c for c in self.c.state()["chats"] if c["id"] == br)["unread"], 0)

    def test_seen_guard_blocks_read_while_mobile_list_panel_open_and_marks_on_unmask(self):
        br_a = self.below("H-1", "읽음가드A")
        br_b = self.below("H-1", "읽음가드B")
        self.seed_messages(br_a, "읽음A", pairs=3)
        self.seed_messages(br_b, "읽음B", pairs=2)

        page = self.open_page(width=390, height=640, url=f"{self.url}#chat/{br_a}")
        page.locator(".head h1", has_text="읽음가드A").wait_for()
        self.live_chat(page)

        seen_calls = []
        page.on("request", lambda req: seen_calls.append(req.url.rsplit("/", 1)[1]) if "/api/seen/" in req.url else None)

        # Open mobile list overlay over active chat A
        self.press(page.locator(".head .list-toggle"))
        page.locator("body.mobile-list-open #sidebar .chat-row").first.wait_for()
        seen_calls.clear()

        # New assistant message arrives on A while mobile list overlay masks A
        self.c.say(br_a, "패널 열린 동안 도착 테스트", cards=[])
        m1 = self.c.read(br_a)["waiting"][-1]["id"]
        self.c.reply("elm", br_a, [m1], "패널 뒤에 도착한 새 답장 1", "answered")

        # Trigger live refresh while panel is open -> list shows unread, /api/seen/A MUST NOT be called!
        self.refresh_after_pending_state(page)
        page.locator(f'#sidebar .branch-row:has(.chat-row[href="#chat/{br_a}"]) .unread-count.has-unread').wait_for(timeout=5000)
        page.wait_for_timeout(150)
        self.assertNotIn(br_a, seen_calls)

        # Switching to DIFFERENT branch B from open panel MUST NOT mark A seen!
        self.press(page.locator(f'#sidebar .chat-row[href="#chat/{br_b}"]'))
        page.locator("body.mobile-list-open").wait_for(state="detached")
        page.locator(".head h1", has_text="읽음가드B").wait_for()
        self.live_chat(page)
        page.wait_for_timeout(150)
        self.assertNotIn(br_a, seen_calls)

        # Go back to A -> now A is visibly unmasked -> /api/seen/A fires!
        page.go_back()
        page.locator(".head h1", has_text="읽음가드A").wait_for()
        self.live_chat(page)
        page.wait_for_timeout(150)
        self.assertIn(br_a, seen_calls)

        # Open panel again, deliver another reply, then close panel back to SAME branch A -> fires /api/seen/A only AFTER closing!
        self.press(page.locator(".head .list-toggle"))
        page.locator("body.mobile-list-open #sidebar .chat-row").first.wait_for()
        seen_calls.clear()

        self.c.say(br_a, "같은 갈래 닫기 테스트", cards=[])
        m2 = self.c.read(br_a)["waiting"][-1]["id"]
        self.c.reply("elm", br_a, [m2], "패널 뒤에 도착한 새 답장 2", "answered")
        self.refresh_after_pending_state(page)
        page.locator(f'#sidebar .branch-row:has(.chat-row[href="#chat/{br_a}"]) .unread-count.has-unread').wait_for(timeout=5000)
        page.wait_for_timeout(150)
        self.assertNotIn(br_a, seen_calls)

        # Close panel by selecting same branch A -> unmasks A -> /api/seen/A fires now!
        self.press(page.locator(f'#sidebar .chat-row[href="#chat/{br_a}"]'))
        page.locator("body.mobile-list-open").wait_for(state="detached")
        page.wait_for_timeout(200)
        self.assertIn(br_a, seen_calls)

        # Unfold 760 -> 761 while panel masks another new reply -> auto-unmasks A and fires /api/seen/A!
        page.set_viewport_size({"width": 760, "height": 640})
        page.wait_for_timeout(80)
        self.press(page.locator(".head .list-toggle"))
        page.locator("body.mobile-list-open #sidebar .chat-row").first.wait_for()
        seen_calls.clear()

        self.c.say(br_a, "언폴드 언마스크 테스트", cards=[])
        m3 = self.c.read(br_a)["waiting"][-1]["id"]
        self.c.reply("elm", br_a, [m3], "언폴드 전 도착 답장", "answered")
        self.refresh_after_pending_state(page)
        page.locator(f'#sidebar .branch-row:has(.chat-row[href="#chat/{br_a}"]) .unread-count.has-unread').wait_for(timeout=5000)
        page.wait_for_timeout(150)
        self.assertNotIn(br_a, seen_calls)

        page.set_viewport_size({"width": 761, "height": 640})
        page.locator("body.mobile-list-open").wait_for(state="detached")
        page.wait_for_timeout(200)
        self.assertIn(br_a, seen_calls)

    def test_independent_state_refresh_same_branch_card_jump_and_close_click_shield(self):
        br_a = self.below("H-1", "독립갱신A")
        self.seed_messages(br_a, "독립A", pairs=3)
        self.c.say(br_a, "결정이 필요해", cards=[])
        m = self.c.read(br_a)["waiting"][-1]["id"]
        task_id = self.c.reply(
            "elm", br_a, [m], "네", "taking", "패널 테스트 결정", "합성 완료",
            datetime.now(timezone.utc) + timedelta(hours=3),
        )["task"]["id"]
        self.c.propose("elm", task_id, "안건을 골라주세요", ["옵션1", "옵션2"], "", "이유")

        page = self.open_page(width=344, height=640, url=f"{self.url}#chat/{br_a}")
        page.locator(".head h1", has_text="독립갱신A").wait_for()
        self.live_chat(page)

        # 1) Same-branch card deep-link from open mobile list overlay:
        #    closes panel, jumps to card, pushes ZERO duplicate history entries!
        hist_before = page.evaluate("() => history.length")
        self.press(page.locator(".head .list-toggle"))
        page.locator("body.mobile-list-open #sidebar .turn-row").first.wait_for()
        self.press(page.locator("#sidebar .turn-row").first)
        page.locator("body.mobile-list-open").wait_for(state="detached")
        self.assertEqual(page.evaluate("() => history.length"), hist_before)

        # 2) Accidental click-through shield: immediate trailing click on revealed decision button
        #    within <350ms of closing panel is swallowed (0 /api/decide/ calls)!
        decide_calls = []
        page.on("request", lambda r: decide_calls.append(r.url) if "/api/decide/" in r.url else None)
        page.evaluate("() => document.querySelector('.decide .options button.option')?.click()")
        page.wait_for_timeout(120)
        self.assertEqual(decide_calls, [])

        # Wait past 350ms shield -> genuine click now works cleanly
        page.wait_for_timeout(300)

        # 3) Independent /api/state refresh while GET /api/chats/{br_a} is slow/held:
        #    decide card -> /api/state resolves while /api/chats/{br_a} stays held -> #sidebar-stale clears immediately!
        held_chat, hold_chat = [], [True]
        page.route(f"**/api/chats/{br_a}*", lambda r: held_chat.append(r) if hold_chat[0] and r.request.method == "GET" else r.continue_())
        self.press(page.locator(".decide .options button.option", has_text="옵션1").first)
        page.locator("#toast:not([hidden])").wait_for()
        self.assertEqual(len(decide_calls), 1)

        self.press(page.locator(".head .list-toggle"))
        page.locator("body.mobile-list-open #sidebar .chat-row").first.wait_for()
        # Even though GET /api/chats/{br_a} is STILL held, /api/state already resolved -> stale banner is hidden & turn-row cleared!
        page.locator("#sidebar-stale").wait_for(state="hidden", timeout=3000)
        self.assertEqual(page.locator("#sidebar .turn-row").count(), 0)
        self.assertGreaterEqual(len(held_chat), 1)

        hold_chat[0] = False
        for r in list(held_chat):
            r.continue_()
        held_chat.clear()


class MobileNavInWebKit(MobileNav):
    engine = "webkit"


if __name__ == "__main__":
    unittest.main()
