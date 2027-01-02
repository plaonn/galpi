"""Focused synthetic browser tests for H144: outer app shell, home navigation,
branch header hierarchy/origin distinction, and desktop left+right sidebar resize.

Covers desktop & mobile, Chromium & WebKit, keyboard accessibility, light & dark
themes, text selection, scroll/panel state, IME/draft preservation, and back behavior.
All records and words are synthetic.
"""

from datetime import datetime, timedelta, timezone
import re
import unittest

from test_ui import Page, sync_playwright


@unittest.skipUnless(sync_playwright, "playwright is not installed")
class ShellHeaderResize(Page):
    names = {"elm", "lark"}
    engine = "chromium"

    def setUp(self):
        super().setUp()
        if self.engine == "webkit":
            self.browser = self.play.webkit.launch()
            self.addCleanup(self.browser.close)

    def open_page(self, width, height=850, *, scheme="light", url_hash=""):
        mobile = width < 500
        ctx = self.browser.new_context(
            viewport={"width": width, "height": height},
            has_touch=mobile,
            is_mobile=mobile,
            color_scheme=scheme,
        )
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        page.set_default_timeout(12_000)
        errors = []
        page.on("pageerror", lambda e: "ViewTransition opt-in" in str(e) or errors.append(str(e)))
        self.addCleanup(lambda: self.assertEqual(errors, []))
        page.goto(self.url + url_hash)
        page.wait_for_selector(".chats:visible .chat-row, #main .head, #main .home-empty")
        return ctx, page

    def seed_branch_with_tasks(self, name="합성 갈래", messages=18):
        self.c.state()
        br = self.below("H-1", name)
        soon = datetime.now(timezone.utc) + timedelta(hours=3)
        self.c.say(br, f"{name} 작업 부탁해요", cards=[])
        m = self.c.read(br)["waiting"][-1]["id"]
        tid = self.c.reply("elm", br, [m], "맡을게요", "taking", f"{name} 작업", "합성 완료 기준", soon)["task"]["id"]
        for i in range(messages):
            self.c.say(br, f"{name} 메시지 {i:02d} " + "레이아웃과 스크롤이 유지되는지 확인하는 합성 문장입니다. " * 2, cards=[])
            wm = self.c.read(br)["waiting"][-1]["id"]
            self.c.reply("elm", br, [wm], f"{name} 답변 {i:02d} " + "충분한 길이를 가진 합성 응답 문장입니다. " * 2, "answered")
        return br, tid

    def fits(self, page):
        self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth - innerWidth"), 0)

    def test_logo_home_removes_bottom_left_and_direct_header_icons_preserve_routes(self):
        br, tid = self.seed_branch_with_tasks("읽지않은갈래", messages=2)
        # Ensure H-1 and br have unread assistant replies
        self.c.say("H-1", "기본 대화 안부")
        m_root = self.c.read("H-1")["waiting"][-1]["id"]
        self.c.reply("elm", "H-1", [m_root], "새 기본 답장입니다", "answered")
        unread_before = {c["id"]: c["unread"] for c in self.c.state()["chats"]}
        self.assertGreater(unread_before["H-1"], 0)
        self.assertGreater(unread_before[br], 0)

        for width in (1280, 390):
            for scheme in ("light", "dark"):
                with self.subTest(width=width, scheme=scheme):
                    seen_calls = []
                    _ctx, page = self.open_page(width, 844 if width < 500 else 850, scheme=scheme, url_hash="")
                    page.on("request", lambda req: seen_calls.append(req.url) if "/api/seen/" in req.url else None)

                    # Bottom-left area is completely removed on both desktop and mobile
                    self.assertEqual(page.locator(".sidebar .records, .sidebar .looks-open, .sidebar .version-open").count(), 0)
                    self.assertEqual(page.locator("#main .records, #main .looks-open, #main .version-open").count(), 0)

                    # Home selects NO branch, sends NO /api/seen/, and renders text logo with no new logo graphic
                    self.assertEqual(page.locator(".chat-row[aria-current]").count(), 0)
                    self.assertEqual(seen_calls, [])
                    brand = page.locator("#main .brand" if width < 500 else "#brand-home")
                    self.assertEqual(brand.inner_text().strip(), "갈피")
                    self.assertEqual(brand.locator("svg, img").count(), 0)
                    self.assertEqual(brand.get_attribute("aria-current"), "page")
                    self.fits(page)

                    # Right of logo row: direct icon entries for 작업 보기 (/records) & 설정 (dialog)
                    records_icon = page.locator("#main .records-open" if width < 500 else "#records-open")
                    settings_icon = page.locator("#main .settings-open" if width < 500 else "#settings-open")
                    self.assertEqual(records_icon.get_attribute("href"), "/records")
                    self.assertEqual(records_icon.get_attribute("aria-label"), "작업 보기")
                    self.assertEqual(settings_icon.get_attribute("aria-label"), "설정")
                    if width < 500:
                        self.assertGreaterEqual(records_icon.bounding_box()["height"], 43.5)
                        self.assertGreaterEqual(settings_icon.bounding_box()["height"], 43.5)

                    # Settings icon opens Settings dialog with preserved 비서 관리 & 실행 버전, and Escape restores focus
                    settings_icon.focus()
                    page.keyboard.press("Enter")
                    page.locator("dialog.settings-dialog[open]").wait_for()
                    self.assertIn("비서 관리 ›", page.locator("dialog.settings-dialog .looks-open").inner_text())
                    self.assertIn("실행 버전 ›", page.locator("dialog.settings-dialog .version-open").inner_text())
                    page.keyboard.press("Escape")
                    page.locator("dialog").wait_for(state="hidden")
                    self.assertTrue(page.evaluate("() => document.activeElement?.classList.contains('settings-open')"))

                    # Existing URL/hash compatibility: #now -> home (no branch selected, no seen)
                    page.goto(self.url + "#now")
                    page.wait_for_selector(".chats:visible .chat-row, #main .home-empty")
                    self.assertEqual(page.locator(".chat-row[aria-current]").count(), 0)
                    self.assertEqual(seen_calls, [])

                    # Navigate to task, then click logo '갈피' on desktop -> returns to actual home without selecting or marking seen
                    if width >= 500:
                        page.goto(self.url + f"#task/{tid}")
                        page.locator(".head h1", has_text="읽지않은갈래 작업").wait_for()
                        self.assertIsNone(brand.get_attribute("aria-current"))
                        brand.click()
                        page.locator("main .home-empty").wait_for()
                        self.assertEqual(page.locator(".chat-row[aria-current]").count(), 0)
                        self.assertEqual(brand.get_attribute("aria-current"), "page")
                        self.assertEqual(seen_calls, [])

                    # Unread counts remain untouched on the server
                    unread_after = {c["id"]: c["unread"] for c in self.c.state()["chats"]}
                    self.assertEqual(unread_after["H-1"], unread_before["H-1"])
                    self.assertEqual(unread_after[br], unread_before[br])

                    # Direct 작업 보기 icon reaches existing /records page cleanly
                    records_icon.click()
                    page.wait_for_url("**/records")
                    page.locator("header nav").wait_for()

    def test_branch_header_breadcrumb_above_title_root_avatar_and_moved_origin(self):
        ids = self.grow("출발갈래", ("옮길갈래", "출발갈래"), "새부모갈래")
        moved_id = ids["옮길갈래"]
        origin_id = ids["출발갈래"]
        new_parent_id = ids["새부모갈래"]
        # Seed a message in 출발갈래 and fork from it? self.grow already started 옮길갈래 from 출발갈래!
        # Now move 옮길갈래 under 새부모갈래 so actual lineage (elm > 새부모갈래) differs from original origin (출발갈래).
        c_before = next(c for c in self.c.state()["chats"] if c["id"] == moved_id)
        self.c.move(moved_id, new_parent_id, origin_id, c_before["move"])
        self.c.set_purpose(moved_id, "계보와 출발점을 구분해 보여 주는 합성 지향점", 0)

        for width in (1280, 390, 320):
            with self.subTest(width=width):
                _ctx, page = self.open_page(width, 844 if width < 500 else 850, url_hash=f"#chat/{moved_id}")
                page.locator(".head h1", has_text="옮길갈래").wait_for()
                self.fits(page)

                # Breadcrumb row is ABOVE h1 and smaller than h1
                geom = page.evaluate("""() => {
                  const path = document.querySelector('.head p.path');
                  const h1 = document.querySelector('.head h1');
                  const purpose = document.querySelector('.head p.purpose');
                  const pr = path.getBoundingClientRect(), hr = h1.getBoundingClientRect(), pur = purpose.getBoundingClientRect();
                  return {
                    pathTop: pr.top, pathBottom: pr.bottom, pathSize: parseFloat(getComputedStyle(path).fontSize),
                    h1Top: hr.top, h1Bottom: hr.bottom, h1Size: parseFloat(getComputedStyle(h1).fontSize),
                    purposeTop: pur.top,
                  };
                }""")
                self.assertLess(geom["pathTop"], geom["h1Top"], geom)
                self.assertLessEqual(geom["pathBottom"], geom["h1Top"] + 2, geom)
                self.assertLess(geom["pathSize"], geom["h1Size"], geom)
                self.assertGreaterEqual(geom["purposeTop"], geom["h1Bottom"] - 2, geom)

                # Actual lineage (.path a) contains ONLY current parents below the root: 새부모갈래
                self.assertEqual(page.locator(".head p.path a").all_inner_texts(), ["새부모갈래"])

                # Original origin is visibly distinct (.origin-link) and jumps to original fork message
                origin_link = page.locator(".head .origin-link")
                origin_link.wait_for()
                self.assertIn("원래 출발: 출발갈래", origin_link.inner_text())
                self.assertIn(f"#chat/{origin_id}/", origin_link.get_attribute("href"))

                # Existing menu & actions preserved
                menu_btn = page.get_by_role("button", name="갈래 메뉴")
                self.assertTrue(menu_btn.is_visible())
                menu_btn.click()
                page.locator("dialog[open]").wait_for()
                dialog_text = page.locator("dialog").inner_text()
                for expected in ("처음 갈라진 말 보기", "현재 연결점 보기", "이 갈래 완료하기", "다른 대화 아래로 옮기기", "옮기기 전 자리로 되돌리기"):
                    self.assertIn(expected, dialog_text)
                page.keyboard.press("Escape")
                page.locator("dialog").wait_for(state="hidden")

                # Clicking original origin link jumps to 출발갈래
                origin_link.click()
                page.locator(".head h1", has_text="출발갈래").wait_for()
                # Unmoved branch has NO redundant origin-link
                self.assertEqual(page.locator(".head .origin-link").count(), 0)

                # Clicking existing assistant icon navigates directly to that assistant's root conversation
                root_link = page.locator(".head .head-root-link")
                self.assertEqual(root_link.locator(".avatar").count(), 1)
                self.assertEqual(root_link.get_attribute("href"), "#chat/H-1")
                root_link.click()
                page.locator(".head h1", has_text="elm").wait_for()
                self.assertIn("언제든 돌아오는 곳", page.locator(".head").inner_text())
                self.assertEqual(page.locator(".head .head-root-link").get_attribute("aria-current"), "page")

    def test_desktop_independent_left_right_resize_persistence_clamping_and_keyboard(self):
        br, _tid = self.seed_branch_with_tasks("리사이즈갈래", messages=24)
        ctx, page = self.open_page(1440, 850, url_hash=f"#chat/{br}")
        page.locator("#panel .progress-steps").wait_for()
        page.locator(".composer [type=submit]:not([disabled])").wait_for()

        widths = lambda: page.evaluate("""() => ({
          left: Math.round(document.querySelector('#sidebar').getBoundingClientRect().width),
          main: Math.round(document.querySelector('#main').getBoundingClientRect().width),
          right: Math.round(document.querySelector('#panel').getBoundingClientRect().width),
          resizing: document.body.classList.contains('resizing'),
          overflowX: document.documentElement.scrollWidth - innerWidth,
        })""")

        init = widths()
        self.assertEqual((init["left"], init["right"], init["resizing"]), (320, 360, False))
        self.assertLessEqual(init["overflowX"], 0)

        # 1) Drag LEFT handle independently (+80px -> 400px); right stays 360px
        lh = page.locator("#resize-left").bounding_box()
        page.mouse.move(lh["x"] + lh["width"] / 2, lh["y"] + 200)
        page.mouse.down()
        page.mouse.move(lh["x"] + lh["width"] / 2 + 80, lh["y"] + 200, steps=6)
        self.assertTrue(page.evaluate("() => document.body.classList.contains('resizing')"))
        page.mouse.up()
        after_left = widths()
        self.assertEqual(after_left["resizing"], False)
        self.assertAlmostEqual(after_left["left"], 400, delta=3)
        self.assertEqual(after_left["right"], 360)

        # 2) Drag RIGHT handle independently (drag left by 70px -> 430px); left stays ~400px
        rh = page.locator("#resize-right").bounding_box()
        page.mouse.move(rh["x"] + rh["width"] / 2, rh["y"] + 200)
        page.mouse.down()
        page.mouse.move(rh["x"] + rh["width"] / 2 - 70, rh["y"] + 200, steps=6)
        page.mouse.up()
        after_right = widths()
        self.assertEqual(after_right["resizing"], False)
        self.assertAlmostEqual(after_right["left"], after_left["left"], delta=1)
        self.assertAlmostEqual(after_right["right"], 430, delta=3)

        # 3) Persists independently across reload and syncs across tabs
        page.reload()
        page.locator("#panel .progress-steps").wait_for()
        reloaded = widths()
        self.assertEqual((reloaded["left"], reloaded["right"]), (after_right["left"], after_right["right"]))

        tab2 = ctx.new_page()
        tab2.goto(self.url + f"#chat/{br}")
        tab2.locator("#panel .progress-steps").wait_for()
        self.assertEqual(
            tab2.evaluate("() => [Math.round(document.querySelector('#sidebar').getBoundingClientRect().width), Math.round(document.querySelector('#panel').getBoundingClientRect().width)]"),
            [reloaded["left"], reloaded["right"]],
        )
        tab2.close()

        # 4) Escape cancels active drag and restores previous width
        lh2 = page.locator("#resize-left").bounding_box()
        page.mouse.move(lh2["x"] + lh2["width"] / 2, lh2["y"] + 200)
        page.mouse.down()
        page.mouse.move(lh2["x"] + lh2["width"] / 2 + 100, lh2["y"] + 200, steps=4)
        page.keyboard.press("Escape")
        page.mouse.up()
        self.assertEqual(widths()["left"], reloaded["left"])
        self.assertFalse(widths()["resizing"])

        # 5) Keyboard accessibility on BOTH handles (Arrow, Shift+Arrow, Home, End, Enter reset)
        left_sep = page.locator("#resize-left")
        right_sep = page.locator("#resize-right")
        left_sep.focus()
        page.keyboard.press("ArrowRight")
        self.assertEqual(widths()["left"], reloaded["left"] + 16)
        self.assertEqual(left_sep.get_attribute("aria-valuenow"), str(reloaded["left"] + 16))
        page.keyboard.press("Shift+ArrowLeft")
        self.assertEqual(widths()["left"], reloaded["left"] + 16 - 48)
        page.keyboard.press("Home")
        self.assertEqual(widths()["left"], 240)
        page.keyboard.press("End")
        # Minimum main width (>= 380px) strictly enforced
        at_end = widths()
        self.assertGreaterEqual(at_end["main"], 380)
        self.assertLessEqual(at_end["overflowX"], 0)
        page.keyboard.press("Enter")
        self.assertEqual(widths()["left"], 320)

        right_sep.focus()
        page.keyboard.press("ArrowLeft")
        self.assertEqual(widths()["right"], reloaded["right"] + 16)
        self.assertEqual(right_sep.get_attribute("aria-valuenow"), str(reloaded["right"] + 16))
        page.keyboard.press("Home")
        self.assertEqual(widths()["right"], 260)
        page.keyboard.press("End")
        at_right_end = widths()
        self.assertGreaterEqual(at_right_end["main"], 380)
        self.assertLessEqual(at_right_end["overflowX"], 0)

        # 6) Shrinking viewport clamps both sidebars to preserve minimum main width & zero overflow
        page.set_viewport_size({"width": 1180, "height": 850})
        page.wait_for_function("() => document.querySelector('#main').getBoundingClientRect().width >= 380")
        shrunk = widths()
        self.assertGreaterEqual(shrunk["left"], 240)
        self.assertGreaterEqual(shrunk["right"], 260)
        self.assertGreaterEqual(shrunk["main"], 380)
        self.assertLessEqual(shrunk["overflowX"], 0)

        # Double-click resets right handle back to 360px
        page.set_viewport_size({"width": 1440, "height": 850})
        page.wait_for_function("() => Math.round(document.querySelector('#panel').getBoundingClientRect().width) === 640")
        page.locator("#resize-right").dblclick()
        self.assertEqual(widths()["right"], 360)

    def test_resize_preserves_selection_scroll_panel_state_ime_draft_and_back_history(self):
        br_a, _ = self.seed_branch_with_tasks("보존갈래가", messages=24)
        br_b, _ = self.seed_branch_with_tasks("보존갈래나", messages=6)
        msgs = self.c.show(br_a)["messages"]
        mid_id = msgs[len(msgs) // 2]["id"]

        _ctx, page = self.open_page(1440, 850, url_hash=f"#chat/{br_b}")
        page.locator(".composer [type=submit]:not([disabled])").wait_for()
        page.locator(f'#chats .chat-row[href="#chat/{br_a}"]').click()
        page.locator(".head h1", has_text="보존갈래가").wait_for()
        page.locator(".composer [type=submit]:not([disabled])").wait_for()

        # Scroll chat to middle (not bottom) and verify it does NOT jump to bottom on resize
        page.evaluate("""(mid) => {
          const sc = document.querySelector('#main .scroll');
          const el = sc.querySelector(`[data-message="${mid}"]`);
          sc.scrollTop += (el.getBoundingClientRect().top - sc.getBoundingClientRect().top) - 90;
        }""", str(mid_id))
        before_top = page.evaluate("() => document.querySelector('#main .scroll').scrollTop")
        self.assertGreater(before_top, 100)

        # Focus composer, type draft, and start active IME composition
        box = page.locator(".composer textarea")
        box.focus()
        box.fill("작성 중인 초안 ")
        page.evaluate("""() => {
          const ta = document.querySelector('.composer textarea');
          ta.dispatchEvent(new CompositionEvent('compositionstart', { bubbles: true, data: '' }));
          ta.value += 'ㅎ';
          ta.dispatchEvent(new CompositionEvent('compositionupdate', { bubbles: true, data: 'ㅎ' }));
          ta.dispatchEvent(new InputEvent('input', { bubbles: true, isComposing: true, inputType: 'insertCompositionText', data: 'ㅎ' }));
        }""")

        # Drag left handle while composing -> focus, draft, IME composition, and scroll stay intact
        lh = page.locator("#resize-left").bounding_box()
        page.mouse.move(lh["x"] + lh["width"] / 2, lh["y"] + 150)
        page.mouse.down()
        page.mouse.move(lh["x"] + lh["width"] / 2 + 50, lh["y"] + 150, steps=5)
        page.mouse.up()

        state_after = page.evaluate("""() => {
          const ta = document.querySelector('.composer textarea');
          const sc = document.querySelector('#main .scroll');
          return {
            focused: document.activeElement === ta,
            value: ta.value,
            scrollTop: sc.scrollTop,
            distFromBottom: sc.scrollHeight - sc.clientHeight - sc.scrollTop,
            resizing: document.body.classList.contains('resizing'),
          };
        }""")
        self.assertTrue(state_after["focused"])
        self.assertEqual(state_after["value"], "작성 중인 초안 ㅎ")
        self.assertGreater(state_after["distFromBottom"], 100)
        self.assertFalse(state_after["resizing"])

        # End composition cleanly
        page.evaluate("""() => {
          const ta = document.querySelector('.composer textarea');
          ta.dispatchEvent(new CompositionEvent('compositionend', { bubbles: true, data: '한' }));
        }""")

        # Text selection works cleanly after resize release
        selected = page.evaluate("""() => {
          const b = document.querySelector('#main .message .bubble');
          const r = document.createRange();
          r.selectNodeContents(b);
          const s = getSelection();
          s.removeAllRanges();
          s.addRange(r);
          return String(s).trim().length;
        }""")
        self.assertGreater(selected, 5)
        page.evaluate("() => getSelection().removeAllRanges()")

        # Panel fold state preserved across left resize; reopening restores remembered right width
        rh = page.locator("#resize-right").bounding_box()
        page.mouse.move(rh["x"] + rh["width"] / 2, rh["y"] + 150)
        page.mouse.down()
        page.mouse.move(rh["x"] + rh["width"] / 2 - 60, rh["y"] + 150, steps=5)
        page.mouse.up()
        remembered_right = page.evaluate("() => Math.round(document.querySelector('#panel').getBoundingClientRect().width)")
        self.assertAlmostEqual(remembered_right, 420, delta=3)

        page.locator("#panel").get_by_role("button", name="접기").click()
        page.locator("#panel").wait_for(state="hidden")
        lh2 = page.locator("#resize-left").bounding_box()
        page.mouse.move(lh2["x"] + lh2["width"] / 2, lh2["y"] + 150)
        page.mouse.down()
        page.mouse.move(lh2["x"] + lh2["width"] / 2 - 40, lh2["y"] + 150, steps=4)
        page.mouse.up()
        self.assertFalse(page.locator("#panel").is_visible())

        page.locator("#strip").click()
        page.locator("#panel").wait_for(state="visible")
        self.assertEqual(page.evaluate("() => Math.round(document.querySelector('#panel').getBoundingClientRect().width)"), remembered_right)

        # Browser Back still goes straight back to 보존갈래나 (resize never pushed history)
        page.go_back()
        page.locator(".head h1", has_text="보존갈래나").wait_for()

    def test_breadcrumb_starts_below_the_root_which_only_the_avatar_leads_to(self):
        self.c.state()
        child = self.below("H-1", "합성 프로젝트 " + "아주 긴 이름 " * 3)
        grand = self.below(child, "합성 갈래 " + "아주 긴 이름 " * 3)
        deep = self.below(grand, "합성 끝 갈래")
        root_href = "#chat/H-1"
        cases = [("#chat/H-1", []), (f"#chat/{child}", []), (f"#chat/{grand}", [child]), (f"#chat/{deep}", [child, grand]),
                 ("#new/H-1", []), (f"#new/{child}", [child])]

        for width in (344, 390, 700, 1280):
            _ctx, page = self.open_page(width, url_hash="#chat/H-1")
            for where, above in cases:
                with self.subTest(width=width, where=where):
                    page.goto(self.url + where)
                    page.locator(f"#main .head h1").wait_for()
                    page.wait_for_function("(n) => document.querySelectorAll('#main .head a.up').length === n", arg=len(above))
                    head = page.locator("#main .head")
                    self.assertEqual([a.get_attribute("href") for a in head.locator("a.up").all()], [f"#chat/{x}" for x in above])
                    self.assertEqual(head.locator(".head-top").count(), 1 if above else 0)
                    self.assertEqual(head.locator(f'a[href="{root_href}"]').count(), 1)
                    self.assertEqual(head.locator(f'a.head-root-link[href="{root_href}"]').count(), 1)
                    self.assertIn("elm 기본 대화", head.locator(".head-root-link").get_attribute("aria-label"))
                    self.assertNotRegex(head.inner_text(), "↩|뿌리")
                    self.fits(page)

            with self.subTest(width=width, part="keys and history"):
                page.goto(self.url + f"#chat/{deep}")
                up = page.locator(f'#main .head a.up[href="#chat/{grand}"]')
                self.assertTrue(up.get_attribute("aria-label").endswith("로 돌아가기"))
                up.focus()
                page.keyboard.press("Enter")
                page.wait_for_url(f"**/#chat/{grand}")
                page.locator("#main .head h1", has_text="합성 갈래").wait_for()
                page.go_back()  # the browser's own way back goes where one was, not to the one above
                page.wait_for_url(f"**/#chat/{deep}")
                page.locator("#main .head h1", has_text="합성 끝 갈래").wait_for()
                page.locator("#main .head .head-root-link").focus()
                page.keyboard.press("Enter")
                page.wait_for_url("**/#chat/H-1")
                page.go_back()
                page.wait_for_url(f"**/#chat/{deep}")

    def test_mobile_drawer_and_dark_theme_tokens_remain_accessible(self):
        br, _ = self.seed_branch_with_tasks("모바일갈래", messages=4)
        for scheme in ("light", "dark"):
            with self.subTest(scheme=scheme):
                _ctx, page = self.open_page(390, 844, scheme=scheme, url_hash=f"#chat/{br}")
                page.locator(".head h1", has_text="모바일갈래").wait_for()
                # Resize handles hidden on mobile
                self.assertEqual(page.locator(".resize-handle:visible").count(), 0)
                # Mobile #drop drawer opens and closes via Escape & veil as before
                page.locator("#strip").click()
                page.locator("#drop .progress-steps").wait_for()
                page.keyboard.press("Escape")
                page.locator("#drop").wait_for(state="detached")
                self.fits(page)

                # Navigate to mobile home: dark CSS tokens keep brand & header icons high-contrast
                page.evaluate("() => { location.hash = '#chats'; }")
                page.locator("#main .home-head .brand").wait_for()
                page.evaluate("""() => {
                  document.documentElement.style.setProperty('--bg', '#171716');
                  document.documentElement.style.setProperty('--surface', '#222220');
                  document.documentElement.style.setProperty('--soft', '#1d1d1b');
                  document.documentElement.style.setProperty('--text', '#ecece7');
                  document.documentElement.style.setProperty('--dim', '#b5b5ad');
                  document.documentElement.style.setProperty('--accent', '#8ab8ec');
                }""")
                ratios = page.evaluate("""() => {
                  const rgb = (c) => c.match(/[\\d.]+/g).map(Number);
                  const lum = (c) => c.slice(0, 3).map((v) => (v /= 255) <= .03928 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4).reduce((n, v, i) => n + v * [.2126, .7152, .0722][i], 0);
                  const ratio = (fg, bg) => { const [a, b] = [lum(rgb(fg)), lum(rgb(bg))].sort((x, y) => y - x); return (a + .05) / (b + .05); };
                  const headBg = getComputedStyle(document.querySelector('#main .home-head')).backgroundColor;
                  return {
                    brand: ratio(getComputedStyle(document.querySelector('#main .brand')).color, headBg),
                    records: ratio(getComputedStyle(document.querySelector('#main .records-open')).color, headBg),
                    settings: ratio(getComputedStyle(document.querySelector('#main .settings-open')).color, headBg),
                  };
                }""")
                for k, v in ratios.items():
                    self.assertGreaterEqual(v, 4.5, (k, v))
                self.fits(page)


class ShellHeaderResizeWebkit(ShellHeaderResize):
    engine = "webkit"


if __name__ == "__main__":
    unittest.main()
