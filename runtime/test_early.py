"""A conversation that was opened before is there to read at once, and nothing on it can be acted on until the server has said how things are.
Everything here is made up."""

import re
import unittest

import test_ui


class Early(test_ui.Page):
    def setUp(self):
        super().setUp()
        self.c.state()
        self.branch = self.below("H-1", "딴 갈래")
        self.c.say("H-1", "처음에 한 말")
        self.held, self.holding, self.seen = [], False, []

    def open(self, width=1440):
        page = self.browser.new_context(viewport={"width": width, "height": 850}).new_page()
        page.set_default_timeout(15000)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        self.addCleanup(lambda: self.assertEqual(errors, []))
        page.on("request", lambda r: self.seen.append(r.url.rsplit("/", 1)[1]) if "/api/seen/" in r.url else None)
        page.route("**/api/chats/*", lambda r: self.held.append(r) if self.holding and r.request.method == "GET" else r.continue_())
        page.goto(self.url + "#chat/H-1")
        self.composer(page).wait_for()
        return page

    def composer(self, page):
        return page.locator(".composer textarea")

    def live(self, page):
        """Wait until the server response has replaced any cached preview and enabled sending."""
        page.locator("#main .scroll.early").wait_for(state="detached")
        page.locator(".composer [type=submit]:not([disabled])").wait_for()

    def go(self, page, chat):
        page.evaluate("(id) => { location.hash = `#chat/${id}`; }", chat)

    def early(self, page):
        return page.locator("#main .scroll.early")

    def away_and_back(self, page, before=lambda: None):
        self.go(page, self.branch)
        page.locator("h1", has_text="딴 갈래").wait_for()
        self.live(page)
        before()
        self.held.clear()
        self.holding = True
        self.go(page, "H-1")

    def test_c1_what_was_read_before_is_there_at_once_and_nothing_can_be_pressed(self):
        self.take("맡긴 일", judged=True)
        self.c.say("H-1", "볼 곳 https://example.invalid/a 와 [이름](https://example.invalid/b)\n```\nprint(1)\n```", cards=[])
        page = self.open()
        self.assertGreater(page.locator("#main .bubble a").count(), 0)
        self.assertGreater(page.locator("#main .bubble button").count(), 0)
        self.seen.clear()
        self.go(page, self.branch)
        page.locator("h1", has_text="딴 갈래").wait_for()
        self.live(page)
        said = self.s._run(lambda db, now: db.execute("INSERT INTO messages(chat,sender,text,at) VALUES(1,'elm','그 사이에 온 말',?)", (now,)).lastrowid)
        page.wait_for_function("(id) => chat(id).unread > 0", arg="H-1")
        self.holding = True
        took = page.evaluate("""() => new Promise((done) => { const began = performance.now();
          const look = () => (document.querySelector('.scroll.early .bubble') ? done(performance.now() - began) : requestAnimationFrame(look)); location.hash = '#chat/H-1'; look(); })""")
        self.assertLess(took, 1000)
        print(f"\n  opened again -> on the screen {took:.0f} ms (target 100 ms)")
        self.assertIn("처음에 한 말", self.early(page).inner_text())
        self.assertEqual(self.early(page).locator("a[href], button:not([disabled]), textarea:not([disabled]), input:not([disabled]), img").count(), 0)
        self.assertIn("print(1)", self.early(page).inner_text())
        self.assertIn("이름", self.early(page).inner_text())
        # Outer shell stays intact (composer + PC side panel), while all mutating controls stay disabled until confirmed.
        self.assertEqual(page.locator("#main .composer textarea").count(), 1)
        self.assertEqual(page.locator("#main button:not([disabled], .list-toggle)").count(), 0)  # the way to the list changes nothing
        self.assertEqual(page.locator("#panel").is_visible(), True)
        self.assertEqual(page.locator("#panel .tasks a[href], #panel .tasks button:not([disabled])").count(), 0)
        self.assertIn("확인하고 있어요", page.locator("#main [role=status]").inner_text())
        page.wait_for_timeout(300)
        self.assertEqual(self.seen, [])  # opened, but not told as read
        self.assertGreater(page.evaluate("chat('H-1').unread"), 0)
        self.holding = False
        for r in self.held:
            r.continue_()
        self.live(page)
        self.assertEqual(self.early(page).count(), 0)
        self.assertIn("그 사이에 온 말", page.locator("#main .messages").inner_text())
        self.until(["H-1"], lambda: (page.wait_for_timeout(20), self.seen[:1])[1])
        self.assertTrue(said)

    def test_remembered_screen_asks_for_no_history_and_shows_nothing_not_yet_answered(self):
        task = self.c.give('elm', '합성 작업')['task']
        def decide(card, title, choice):
            self.c.propose('elm', task, title, ['가', '나'], '', '합성 이유', 'choice')
            self.c.decide(card, choice)
        decide('D-1', '처음 형식', '가')
        page = self.open()
        asked = []
        page.on('request', lambda r: asked.append(r.url) if '/api/look_back/' in r.url else None)
        page.get_by_text('처음 형식').first.wait_for()
        self.away_and_back(page, lambda: decide('D-2', '새 형식', '나'))
        self.early(page).wait_for()
        self.assertEqual(page.locator('#context').count(), 0)
        self.assertNotIn('새 형식', page.locator('#main').inner_text())  # the server has not answered yet
        self.holding = False
        for r in self.held:
            r.continue_()
        page.get_by_text('새 형식').first.wait_for()
        self.assertEqual(page.locator('#context').count(), 0)
        self.assertEqual(asked, [])

    def test_c1_a_server_that_does_not_answer_leaves_the_words_and_one_that_refuses_does_not(self):
        page = self.open()
        self.away_and_back(page)
        self.early(page).wait_for()
        self.until(1, lambda: (page.wait_for_timeout(20), len(self.held))[1])
        self.held.pop().fulfill(status=503, json={"message": "밀려 있습니다."})
        self.until(True, lambda: page.evaluate("document.body.classList.contains('offline')"))
        self.assertIn("처음에 한 말", self.early(page).inner_text())
        page.evaluate("void refresh()")
        self.until(1, lambda: (page.wait_for_timeout(20), len(self.held))[1])
        self.held.pop().abort()
        page.wait_for_timeout(200)
        self.assertIn("처음에 한 말", self.early(page).inner_text())
        page.evaluate("void refresh()")
        self.until(1, lambda: (page.wait_for_timeout(20), len(self.held))[1])
        self.held.pop().fulfill(status=404, json={"message": "없는 기록입니다."})
        page.locator("#main", has_text="없는 기록입니다.").wait_for()
        self.assertNotIn("처음에 한 말", page.locator("#main").inner_text())
        self.go(page, self.branch)
        self.go(page, "H-1")
        page.locator("#main .calm[role=status]").wait_for()  # and it is not remembered either
        self.assertEqual(self.early(page).count(), 0)

    def test_c2_what_the_user_wrote_there_since_is_never_missing(self):
        page = self.open()
        self.holding = True
        self.composer(page).fill("방금 쓴 말")
        page.locator(".composer [type=submit]").click()
        self.until(True, lambda: (page.wait_for_timeout(20), any(m["text"] == "방금 쓴 말" for m in self.c.show("H-1")["messages"]))[1])
        self.go(page, self.branch)
        self.until(True, lambda: (page.wait_for_timeout(20), len(self.held) > 1)[1])
        self.go(page, "H-1")
        page.locator("#main .calm[role=status]").wait_for()  # it was read before those words, so it is waited for
        self.assertEqual(self.early(page).count(), 0)
        self.holding = False
        for r in self.held:
            r.continue_()
        page.locator("#main .messages", has_text="방금 쓴 말").wait_for()
        self.held.clear()
        self.away_and_back(page)
        self.assertIn("방금 쓴 말", self.early(page).inner_text())

    def test_c2_a_card_that_was_chosen_and_a_file_are_not_there(self):
        self.result("고를 일", RESULT, judged=True)
        page = self.open()
        page.locator("#main", has_text=RESULT).wait_for()
        self.away_and_back(page, lambda: self.c.act("T-1", 2, "accept"))
        self.early(page).wait_for()
        self.assertEqual(page.locator("#main .task-card, #main .card, #main .files, #main .thumb").count(), 0)
        self.assertEqual(self.early(page).locator("button:not([disabled]), a[href]").count(), 0)
        self.assertEqual(page.locator("#main button:not([disabled], .list-toggle)").count(), 0)  # the way to the list changes nothing

    def test_the_user_goes_on_reading_where_it_was(self):
        for n in range(60):
            self.c.say("H-1", f"긴 이야기 {n}\n" + "가나다 " * 30, cards=[])
        page = self.open()
        self.away_and_back(page)
        self.early(page).wait_for()
        self.assertLess(page.evaluate("(() => { const b = document.querySelector('.scroll.early'); return b.scrollHeight - b.clientHeight - b.scrollTop; })()"), 5)
        at = page.evaluate("""() => { const li = [...document.querySelectorAll('.scroll.early [data-early]')][20], b = document.querySelector('.scroll.early');
          b.scrollTop += li.getBoundingClientRect().top - b.getBoundingClientRect().top; return [li.dataset.early, li.getBoundingClientRect().top]; }""")
        self.holding = False
        for r in self.held:
            r.continue_()
        self.live(page)
        self.assertAlmostEqual(page.evaluate("(id) => document.querySelector(`#main [data-message=\"${id}\"]`).getBoundingClientRect().top", at[0]), at[1], delta=2)

        self.away_and_back(page)  # and at the very top it stays there
        self.early(page).wait_for()
        page.evaluate("document.querySelector('.scroll.early').scrollTop = 0")
        self.holding = False
        for r in self.held:
            r.continue_()
        self.live(page)
        self.assertEqual(page.evaluate("document.querySelector('#main .scroll').scrollTop"), 0)

    def test_c3_a_phone_keeps_no_more_than_its_room_and_always_what_is_open(self):
        chats = [self.below("H-1", f"큰 갈래 {n}") for n in range(30)]
        for chat in chats:
            for n in range(4):
                self.c.say(chat, f"{chat} {n} " + "가" * 19000, cards=[])
        page = self.open(width=390)
        for chat in chats:
            self.go(page, chat)
            page.locator("#main .messages", has_text=re.compile(f"^{chat} 0|{chat} 0 ")).first.wait_for()
            self.live(page)
        size, kept = page.evaluate("[[...answers.values()].reduce((n, a) => n + 2 * a.text.length, 0), [...answers.keys()]]")
        self.assertLessEqual(size, 4_000_000)
        self.assertIn(f"chats/{chats[-1]}", kept)
        self.assertLess(sum(f"chats/{chat}" in kept for chat in chats), len(chats))  # background reads also affect recency
        self.assertGreater(len(kept), 15)
        page.evaluate("keepAnswer('chats/H-999', { tag: 'x', text: '가'.repeat(3e6), had: '' })")  # larger than the room by itself
        self.assertEqual(page.evaluate("[...answers.keys()]"), kept)  # other branches are not evicted for an entry that cannot fit


class EarlyLayoutAndScroll(test_ui.Page):
    """Cached preview keeps outer layout identical to server render, keeps PC panel state browser-global
    (separate natural mobile behavior), restores scroll by message ID + relative offset, and pins bottom only when at the last message."""

    def seed_walk_branch(self, name, count=30):
        self.c.state()
        br = self.below("H-1", name)
        st = self.c.steps("elm", br)
        self.c.change_steps(
            "elm", br, st["version"], "계획",
            [
                {"do": "add", "text": f"{name} 1단계", "status": "done", "evidence": "합성 완료"},
                {"do": "add", "text": f"{name} 2단계", "status": "doing", "evidence": "합성 진행"},
                {"do": "add", "text": f"{name} 3단계"},
            ],
        )
        self.c.set_purpose(br, f"{name}의 지향점 문장입니다", 0)
        for i in range(count):
            self.c.say(br, f"{name} 말 {i:02d} " + "폭과 높이가 흔들리지 않는지 확인하는 합성 문장입니다. " * 2, cards=[])
            m = self.c.read(br)["waiting"][-1]["id"]
            self.c.reply("elm", br, [m], f"{name} 답 {i:02d} " + "서버 응답 전후 레이아웃을 비교하는 합성 답변입니다. " * 2, "answered")
        return br

    def open_page(self, width, height=844):
        phone = width < 500
        ctx = self.browser.new_context(viewport={"width": width, "height": height}, has_touch=phone, is_mobile=phone)
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        page.set_default_timeout(15000)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        self.addCleanup(lambda: self.assertEqual(errors, []))
        return page

    def live(self, page):
        page.locator("#main .scroll.early").wait_for(state="detached")
        page.locator(".composer [type=submit]:not([disabled])").wait_for()

    def layout_snapshot(self, page, mid=None):
        return page.evaluate(
            """(mid) => {
              const main = document.querySelector('#main');
              const head = main?.querySelector('.head');
              const scroll = main?.querySelector('.scroll');
              const foot = main?.querySelector('.foot, .foot-note');
              const panel = document.querySelector('#panel');
              const rect = (el) => {
                if (!el) return null;
                const r = el.getBoundingClientRect();
                return [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)];
              };
              const sRect = scroll?.getBoundingClientRect();
              const msg = mid ? scroll?.querySelector(`[data-message="${mid}"], [data-early="${mid}"]`) : null;
              const mRect = msg?.getBoundingClientRect();
              return {
                early: Boolean(scroll?.classList.contains('early')),
                panelVisible: Boolean(panel && !panel.hidden && panel.getBoundingClientRect().width > 0),
                panel: rect(panel),
                main: rect(main),
                head: rect(head),
                scroll: rect(scroll),
                foot: rect(foot),
                msgRelTop: (sRect && mRect) ? (mRect.top - sRect.top) : null,
                distFromBottom: scroll ? (scroll.scrollHeight - scroll.clientHeight - scroll.scrollTop) : null,
                overflowX: document.documentElement.scrollWidth - innerWidth,
              };
            }""",
            str(mid) if mid is not None else None,
        )

    def test_outer_layout_and_scroll_anchor_identical_across_pc_tablet_mobile(self):
        br_a = self.seed_walk_branch("갈래가", count=28)
        br_b = self.seed_walk_branch("갈래나", count=10)
        msgs_a = self.c.show(br_a)["messages"]
        mid_a = msgs_a[len(msgs_a) // 2]["id"]

        for width in (320, 390, 820, 1200, 1440):
            with self.subTest(width=width):
                page = self.open_page(width)
                held, holding = [], [False]
                page.route("**/api/chats/*", lambda r: held.append(r) if holding[0] and r.request.method == "GET" else r.continue_())

                page.goto(self.url + f"#chat/{br_a}")
                self.live(page)
                page.locator(f'[data-message="{mid_a}"]').wait_for()
                # Scroll so mid_a sits 96px below the top of .scroll (not at bottom)
                page.evaluate(
                    """(mid) => {
                      const sc = document.querySelector('#main .scroll');
                      const el = sc.querySelector(`[data-message="${mid}"]`);
                      sc.scrollTop += (el.getBoundingClientRect().top - sc.getBoundingClientRect().top) - 96;
                    }""",
                    str(mid_a),
                )
                before_leave = self.layout_snapshot(page, mid_a)
                self.assertAlmostEqual(before_leave["msgRelTop"], 96, delta=2)
                self.assertEqual(before_leave["panelVisible"], width >= 1180)
                self.assertLessEqual(before_leave["overflowX"], 0)

                # Switch to Branch B
                page.evaluate(f"() => {{ location.hash = '#chat/{br_b}'; }}")
                page.locator(".head h1", has_text="갈래나").wait_for()
                self.live(page)

                # Return to Branch A with delayed /api/chats/*
                held.clear()
                holding[0] = True
                page.go_back()
                page.locator("#main .scroll.early").wait_for()
                during_early = self.layout_snapshot(page, mid_a)

                # Outer geometry MUST match 0px delta during cached preview!
                self.assertEqual(during_early["panelVisible"], before_leave["panelVisible"])
                self.assertEqual(during_early["panel"], before_leave["panel"])
                self.assertEqual(during_early["main"], before_leave["main"])
                self.assertEqual(during_early["head"], before_leave["head"])
                self.assertEqual(during_early["scroll"], before_leave["scroll"])
                self.assertEqual(during_early["foot"], before_leave["foot"])
                self.assertAlmostEqual(during_early["msgRelTop"], before_leave["msgRelTop"], delta=3)
                self.assertLessEqual(during_early["overflowX"], 0)

                # Status pill is visible and accessible with >= 4.5 contrast
                status = page.locator("#main .early-status[role=status]")
                self.assertTrue(status.is_visible())
                self.assertGreater(status.bounding_box()["height"], 18)
                contrast = status.evaluate(
                    """(e) => {
                      const rgb = (c) => c.match(/[\\d.]+/g).map(Number);
                      const light = (c) => c.slice(0, 3).map((v) => (v /= 255) <= .03928 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4).reduce((n, v, i) => n + v * [.2126, .7152, .0722][i], 0);
                      const [a, b] = [light(rgb(getComputedStyle(e).color)), light([255, 255, 255])].sort((x, y) => y - x);
                      return (a + .05) / (b + .05);
                    }"""
                )
                self.assertGreaterEqual(contrast, 4.5)
                if width >= 1180:
                    self.assertEqual(page.locator("#strip").get_attribute("aria-expanded"), "true")
                    self.assertEqual(page.locator("#strip").get_attribute("aria-controls"), "panel")
                else:
                    self.assertEqual(page.locator("#strip").get_attribute("aria-expanded"), "false")
                    self.assertTrue(page.locator("#strip").is_disabled())

                # Release server response -> outer geometry and scroll position stay rock-solid
                holding[0] = False
                for r in held:
                    r.continue_()
                self.live(page)
                after_server = self.layout_snapshot(page, mid_a)
                self.assertEqual(after_server["panel"], before_leave["panel"])
                self.assertEqual(after_server["main"], before_leave["main"])
                self.assertEqual(after_server["head"], before_leave["head"])
                self.assertEqual(after_server["scroll"], before_leave["scroll"])
                self.assertEqual(after_server["foot"], before_leave["foot"])
                self.assertAlmostEqual(after_server["msgRelTop"], before_leave["msgRelTop"], delta=2)
                self.assertLessEqual(after_server["overflowX"], 0)

    def test_pc_panel_state_global_across_branches_reloads_tabs_and_mobile_separate(self):
        br_a = self.seed_walk_branch("전역가", count=6)
        br_b = self.seed_walk_branch("전역나", count=6)

        # PC 1280: fold on A -> stays folded on B (cached & server), after reload, and in a new tab
        page = self.open_page(1280)
        held, holding = [], [False]
        page.route("**/api/chats/*", lambda r: held.append(r) if holding[0] and r.request.method == "GET" else r.continue_())

        page.goto(self.url + f"#chat/{br_a}")
        self.live(page)
        self.assertTrue(page.locator("#panel").is_visible())
        page.locator("#panel").get_by_role("button", name="접기").click()
        page.locator("#panel").wait_for(state="hidden")
        self.assertEqual(page.evaluate("() => localStorage.getItem('panel')"), "folded")

        page.evaluate(f"() => {{ location.hash = '#chat/{br_b}'; }}")
        page.locator(".head h1", has_text="전역나").wait_for()
        self.live(page)
        self.assertFalse(page.locator("#panel").is_visible())

        # Reload preserves folded state globally
        page.reload()
        self.live(page)
        self.assertFalse(page.locator("#panel").is_visible())

        # Second tab in same browser inherits folded state and syncs back when opened
        tab2 = page.context.new_page()
        tab2.set_default_timeout(15000)
        tab2.goto(self.url + f"#chat/{br_a}")
        self.live(tab2)
        self.assertFalse(tab2.locator("#panel").is_visible())
        tab2.locator("#strip").click()
        tab2.locator("#panel").wait_for(state="visible")
        self.assertEqual(tab2.evaluate("() => localStorage.getItem('panel')"), "open")
        page.locator("#panel").wait_for(state="visible")  # synced via storage event!
        tab2.close()

        # Cache br_a in page after reload, then move to br_b so returning to br_a uses cached early preview
        page.evaluate(f"() => {{ location.hash = '#chat/{br_a}'; }}")
        page.locator(".head h1", has_text="전역가").wait_for()
        self.live(page)
        page.evaluate(f"() => {{ location.hash = '#chat/{br_b}'; }}")
        page.locator(".head h1", has_text="전역나").wait_for()
        self.live(page)

        # Toggling panel DURING cached early preview takes effect immediately and survives server response
        held.clear()
        holding[0] = True
        page.evaluate(f"() => {{ location.hash = '#chat/{br_a}'; }}")
        page.locator("#main .scroll.early").wait_for()
        self.assertTrue(page.locator("#panel").is_visible())
        page.locator("#panel").get_by_role("button", name="접기").click()
        page.locator("#panel").wait_for(state="hidden")
        self.assertEqual(page.evaluate("() => localStorage.getItem('panel')"), "folded")
        holding[0] = False
        for r in held:
            r.continue_()
        self.live(page)
        self.assertFalse(page.locator("#panel").is_visible())

        # Resize to mobile (390) -> separate natural dropdown behavior, never overwrites PC localStorage('panel')
        page.set_viewport_size({"width": 390, "height": 844})
        page.wait_for_function("() => !wide.matches")
        self.assertFalse(page.locator("#panel").is_visible())
        self.assertEqual(page.locator("#drop").count(), 0)
        page.locator("#strip").click()
        page.locator("#drop").wait_for(state="visible")
        self.assertEqual(page.evaluate("() => localStorage.getItem('panel')"), "folded")  # untouched by mobile!
        # Navigating to br_b on mobile naturally closes dropdown
        page.evaluate(f"() => {{ location.hash = '#chat/{br_b}'; }}")
        page.locator(".head h1", has_text="전역나").wait_for()
        self.live(page)
        self.assertEqual(page.locator("#drop").count(), 0)
        # Resize back to PC -> still folded as PC global preference
        page.set_viewport_size({"width": 1280, "height": 844})
        page.wait_for_function("() => wide.matches")
        self.assertFalse(page.locator("#panel").is_visible())
        # Open again on PC via keyboard, resize to mobile -> mobile still starts closed (doesn't pop open #drop)
        page.locator("#strip").focus()
        page.keyboard.press("Enter")
        page.locator("#panel").wait_for(state="visible")
        self.assertEqual(page.evaluate("() => document.activeElement?.id"), "strip")
        page.set_viewport_size({"width": 390, "height": 844})
        page.wait_for_function("() => !wide.matches")
        self.assertEqual(page.locator("#drop").count(), 0)
        self.assertEqual(page.evaluate("() => localStorage.getItem('panel')"), "open")

    def test_bottom_pin_only_when_stuck_to_last_message_and_new_messages(self):
        br = self.seed_walk_branch("하단고정", count=25)
        self.c.seen(br, 1 << 40)
        page = self.open_page(1280)
        page.goto(self.url + f"#chat/{br}")
        self.live(page)

        # Case 1: Stuck to bottom -> new assistant message keeps scroll pinned at bottom
        snap0 = self.layout_snapshot(page)
        self.assertLessEqual(snap0["distFromBottom"], 2)
        self.c.say(br, "새 질문 하나", cards=[])
        m = self.c.read(br)["waiting"][-1]["id"]
        self.c.reply("elm", br, [m], "하단 고정 중 도착한 새 답장", "answered")
        page.evaluate("() => refresh()")
        page.locator(".messages .bubble", has_text="하단 고정 중 도착한 새 답장").wait_for()
        self.assertLessEqual(self.layout_snapshot(page)["distFromBottom"], 2)

        # Case 2: Scrolled up even 30px (within old 60px margin!) -> NOT bottom-pinned, must NOT jump when new message arrives!
        page.evaluate("() => { const sc = document.querySelector('#main .scroll'); sc.scrollTop = sc.scrollHeight - sc.clientHeight - 30; }")
        anchor = page.evaluate(
            """() => {
              const sc = document.querySelector('#main .scroll'), top = sc.getBoundingClientRect().top;
              const el = [...sc.querySelectorAll('[data-message]')].find((x) => x.getBoundingClientRect().bottom > top + 1);
              return [el.dataset.message, el.getBoundingClientRect().top - top];
            }"""
        )
        self.c.say(br, "새 질문 둘", cards=[])
        m2 = self.c.read(br)["waiting"][-1]["id"]
        self.c.reply("elm", br, [m2], "위로 올린 뒤 도착한 새 답장", "answered")
        page.evaluate("() => refresh()")
        page.locator(".messages .bubble", has_text="위로 올린 뒤 도착한 새 답장").wait_for(state="attached")
        snap_after = self.layout_snapshot(page, anchor[0])
        self.assertGreater(snap_after["distFromBottom"], 30)  # stayed where reading, did NOT snap to bottom!
        self.assertAlmostEqual(snap_after["msgRelTop"], anchor[1], delta=2)

        # Case 3: Direct user send while scrolled up explicitly pins back to bottom
        page.locator(".composer textarea").fill("직접 보낸 말")
        page.locator(".composer [type=submit]").click()
        page.locator(".messages .bubble", has_text="직접 보낸 말").wait_for()
        self.assertLessEqual(self.layout_snapshot(page)["distFromBottom"], 2)

    def test_consecutive_back_forward_stale_response_and_cache_monotonicity(self):
        br_a = self.seed_walk_branch("연속가", count=22)
        br_b = self.seed_walk_branch("연속나", count=22)
        br_c = self.seed_walk_branch("연속다", count=6)  # not opened during rapid nav
        mid_a = self.c.show(br_a)["messages"][10]["id"]
        mid_b = self.c.show(br_b)["messages"][14]["id"]

        page = self.open_page(1280)
        held = {}
        hold_ids = set()
        seen_calls = []
        page.on("request", lambda req: seen_calls.append(req.url.rsplit("/", 1)[1]) if "/api/seen/" in req.url else None)

        def router(route):
            if route.request.method == "GET":
                for cid in list(hold_ids):
                    if f"/api/chats/{cid}" in route.request.url:
                        held.setdefault(cid, []).append(route)
                        return
            route.continue_()

        page.route("**/api/chats/*", router)

        # Visit A and scroll to mid_a
        page.goto(self.url + f"#chat/{br_a}")
        self.live(page)
        page.evaluate(f"() => {{ const sc = document.querySelector('#main .scroll'), el = sc.querySelector('[data-message=\"{mid_a}\"]'); sc.scrollTop += (el.getBoundingClientRect().top - sc.getBoundingClientRect().top) - 70; }}")

        # Visit B and scroll to mid_b
        page.evaluate(f"() => {{ location.hash = '#chat/{br_b}'; }}")
        page.locator(".head h1", has_text="연속나").wait_for()
        self.live(page)
        page.evaluate(f"() => {{ const sc = document.querySelector('#main .scroll'), el = sc.querySelector('[data-message=\"{mid_b}\"]'); sc.scrollTop += (el.getBoundingClientRect().top - sc.getBoundingClientRect().top) - 110; }}")

        # Put an unread assistant reply in C, hold C and B, then rapidly go C -> Back (B) -> Back (A) -> Forward (B) -> Back (A)
        self.c.say(br_c, "안읽은 질문", cards=[])
        mc = self.c.read(br_c)["waiting"][-1]["id"]
        self.c.reply("elm", br_c, [mc], "아직 안 본 답장", "answered")
        seen_calls.clear()
        hold_ids.update({br_b, br_c})

        page.evaluate(f"() => {{ location.hash = '#chat/{br_c}'; }}")
        page.locator("#main .scroll.early, #main .calm").first.wait_for()
        page.go_back()  # back to B (cached early!)
        page.locator("#main .scroll.early").wait_for()
        page.go_back()  # back to A (cached early -> live!)
        self.live(page)
        self.assertAlmostEqual(self.layout_snapshot(page, mid_a)["msgRelTop"], 70, delta=2)

        # Now release stale delayed C and B responses while sitting on A -> must NOT paint B/C or mark C read!
        hold_ids.clear()
        for reqs in held.values():
            for r in reqs:
                r.continue_()
        held.clear()
        page.wait_for_timeout(200)
        self.assertEqual(page.evaluate("() => location.hash"), f"#chat/{br_a}")
        self.assertEqual(page.locator(".head h1").inner_text().strip(), "연속가")
        self.assertNotIn(br_c, seen_calls)
        self.assertAlmostEqual(self.layout_snapshot(page, mid_a)["msgRelTop"], 70, delta=2)

        # Forward to B restores mid_b at 110px!
        page.go_forward()
        page.locator(".head h1", has_text="연속나").wait_for()
        self.live(page)
        self.assertAlmostEqual(self.layout_snapshot(page, mid_b)["msgRelTop"], 110, delta=2)

        # Out-of-order slow GET for A must never overwrite a fresher cache entry in answers
        page.evaluate(f"() => {{ location.hash = '#chat/{br_a}'; }}")
        page.locator(".head h1", has_text="연속가").wait_for()
        self.live(page)
        old_response = page.evaluate(f"() => answers.get('chats/{br_a}').text")
        page.evaluate(
            """(args) => {
              const [cid, staleBody] = args;
              const real = window.fetch.bind(window);
              let intercepted = false;
              window.__releaseStale = null;
              window.fetch = (u, opts) => {
                if (!intercepted && typeof u === 'string' && u.startsWith(`/api/chats/${cid}`)) {
                  intercepted = true;
                  return new Promise((res) => {
                    window.__releaseStale = () => res(new Response(staleBody, { status: 200, headers: { 'Content-Type': 'application/json', 'ETag': 'W/"stale-old"', 'X-Mark': 'x.1' } }));
                  });
                }
                return real(u, opts);
              };
            }""",
            [br_a, old_response],
        )
        page.evaluate("() => { refresh(); }")
        page.wait_for_function("() => typeof window.__releaseStale === 'function'")
        # Add a fresh message and trigger a newer GET that finishes FIRST
        self.c.say(br_a, "최신 메시지 확인용", cards=[])
        page.evaluate("() => { refresh(); }")
        page.locator(".messages .bubble", has_text="최신 메시지 확인용").wait_for()
        # Now let the stale older GET resolve
        page.evaluate("() => window.__releaseStale()")
        page.wait_for_timeout(150)
        cached_text = page.evaluate(f"() => answers.get('chats/{br_a}').text")
        self.assertIn("최신 메시지 확인용", cached_text)

    def test_ime_composition_and_multiline_draft_preserved_from_early_to_server(self):
        br_a = self.seed_walk_branch("초안가", count=16)
        br_b = self.seed_walk_branch("초안나", count=4)
        page = self.open_page(1280)
        held, holding = [], [False]
        posts = []
        page.on("request", lambda req: posts.append(req.url) if req.method == "POST" and "/api/say/" in req.url else None)
        page.route("**/api/chats/*", lambda r: held.append(r) if holding[0] and r.request.method == "GET" else r.continue_())

        page.goto(self.url + f"#chat/{br_a}")
        self.live(page)
        draft = "첫째 줄 초안\n둘째 줄 초안\n셋째 줄 초안"
        page.locator(".composer textarea").fill(draft)
        before_leave = self.layout_snapshot(page)

        page.evaluate(f"() => {{ location.hash = '#chat/{br_b}'; }}")
        page.locator(".head h1", has_text="초안나").wait_for()
        self.live(page)

        # Return to br_a with server delayed: multiline draft & composer height match immediately
        held.clear()
        holding[0] = True
        page.go_back()
        page.locator("#main .scroll.early").wait_for()
        during_early = self.layout_snapshot(page)
        self.assertEqual(during_early["foot"], before_leave["foot"])
        self.assertEqual(during_early["scroll"], before_leave["scroll"])
        self.assertEqual(page.locator(".composer textarea").input_value(), draft)

        # Attempting to submit while early must send nothing and keep draft intact
        page.evaluate("() => { window.__box = document.querySelector('.composer textarea'); window.__box.focus(); }")
        page.keyboard.press("Enter")
        self.assertEqual(posts, [])
        self.assertEqual(page.locator(".composer textarea").input_value(), draft)

        # Start Korean IME composition inside early composer before server responds
        page.evaluate(
            """() => {
              window.__imeLog = [];
              for (const t of ['compositionstart', 'compositionend', 'blur']) {
                addEventListener(t, (e) => e.target === window.__box && window.__imeLog.push(t), true);
              }
              window.__box.focus();
            }"""
        )
        cdp = page.context.new_cdp_session(page)
        cdp.send("Input.imeSetComposition", {"text": "ㅎ", "selectionStart": 1, "selectionEnd": 1})
        self.assertEqual(posts, [])

        # Release server response -> exact same textarea stays connected with active IME composition!
        holding[0] = False
        for r in held:
            r.continue_()
        self.live(page)
        self.assertTrue(page.evaluate("() => window.__box.isConnected && document.activeElement === window.__box"))
        self.assertEqual(page.evaluate("() => window.__imeLog"), ["compositionstart"])
        cdp.send("Input.insertText", {"text": "한"})
        self.assertEqual(page.locator(".composer textarea").input_value(), draft + "한")

        # Now pressing Enter sends once cleanly!
        page.keyboard.press("Enter")
        page.locator(".messages .bubble", has_text=draft + "한").wait_for()
        self.assertEqual(len(posts), 1)
        # Verify no message content or scroll map leaked into localStorage/sessionStorage
        stored = page.evaluate("() => JSON.stringify([Object.entries(localStorage), Object.entries(sessionStorage)])")
        self.assertNotIn("초안가", stored)
        self.assertNotIn("첫째 줄 초안", stored)

    def test_revisit_bottom_pinned_with_unread_shows_new_line_while_mid_read_keeps_anchor(self):
        br_a = self.seed_walk_branch("새글가", count=20)
        br_b = self.seed_walk_branch("새글나", count=4)
        self.c.seen(br_a, 1 << 40)
        self.c.seen(br_b, 1 << 40)
        mid_a = self.c.show(br_a)["messages"][12]["id"]

        page = self.open_page(1280)
        held, holding = [], [False]
        page.route("**/api/chats/*", lambda r: held.append(r) if holding[0] and r.request.method == "GET" else r.continue_())

        # 1. Visit br_a bottom-pinned, switch to br_b, receive 8 unread replies in br_a, return
        page.goto(self.url + f"#chat/{br_a}")
        self.live(page)
        self.assertLessEqual(self.layout_snapshot(page)["distFromBottom"], 2)

        page.evaluate(f"() => {{ location.hash = '#chat/{br_b}'; }}")
        page.locator(".head h1", has_text="새글나").wait_for()
        self.live(page)

        for i in range(8):
            self.c.say(br_a, f"부재중 물음 {i}", cards=[])
            m = self.c.read(br_a)["waiting"][-1]["id"]
            self.c.reply("elm", br_a, [m], f"부재중 답장 {i}: " + "길게 쌓인 읽지 않은 답장 내용입니다. " * 4, "answered")

        held.clear()
        holding[0] = True
        page.go_back()
        page.locator("#main .scroll.early").wait_for()
        holding[0] = False
        for r in held:
            r.continue_()
        self.live(page)

        marker = page.evaluate(
            """() => {
              const sc = document.querySelector('#main .scroll');
              const nl = sc.querySelector('.new-line');
              if (!nl) return null;
              const sr = sc.getBoundingClientRect(), nr = nl.getBoundingClientRect();
              return { relTop: nr.top - sr.top, relBottom: nr.bottom - sr.top, viewH: sr.height, distFromBottom: sc.scrollHeight - sc.clientHeight - sc.scrollTop };
            }"""
        )
        self.assertIsNotNone(marker)
        self.assertGreaterEqual(marker["relTop"], 0)
        self.assertLessEqual(marker["relBottom"], marker["viewH"])
        self.assertGreater(marker["distFromBottom"], 100)  # stopped at unread divider, not jumped past 8 replies

        # 2. Mid-read anchor MUST stay preserved even when 8 unread replies arrive while away
        self.c.seen(br_a, 1 << 40)
        page.evaluate(f"() => {{ const sc = document.querySelector('#main .scroll'), el = sc.querySelector('[data-message=\"{mid_a}\"]'); sc.scrollTop += (el.getBoundingClientRect().top - sc.getBoundingClientRect().top) - 90; }}")
        self.assertAlmostEqual(self.layout_snapshot(page, mid_a)["msgRelTop"], 90, delta=2)

        page.evaluate(f"() => {{ location.hash = '#chat/{br_b}'; }}")
        page.locator(".head h1", has_text="새글나").wait_for()
        self.live(page)
        for i in range(8):
            self.c.say(br_a, f"중간읽기 부재중 물음 {i}", cards=[])
            m = self.c.read(br_a)["waiting"][-1]["id"]
            self.c.reply("elm", br_a, [m], f"중간읽기 부재중 답장 {i}: " + "답장이 쌓여도 읽던 자리가 유지돼야 합니다. " * 3, "answered")

        held.clear()
        holding[0] = True
        page.go_back()
        page.locator("#main .scroll.early").wait_for()
        self.assertAlmostEqual(self.layout_snapshot(page, mid_a)["msgRelTop"], 90, delta=3)
        holding[0] = False
        for r in held:
            r.continue_()
        self.live(page)
        self.assertAlmostEqual(self.layout_snapshot(page, mid_a)["msgRelTop"], 90, delta=2)

    def test_composer_growth_and_viewport_shrink_preserve_bottom_pin_without_overriding_user_scroll(self):
        br = self.seed_walk_branch("높이유지", count=24)
        self.c.seen(br, 1 << 40)
        page = self.open_page(1280, height=844)
        page.goto(self.url + f"#chat/{br}")
        self.live(page)
        self.assertLessEqual(self.layout_snapshot(page)["distFromBottom"], 2)

        # 1. Grow composer by two lines (and add another line on top) while pinned at bottom -> new reply must stay pinned at 0px from bottom
        before_foot_h = self.layout_snapshot(page)["foot"][3]
        page.locator(".composer textarea").fill("첫째 줄\n둘째 줄\n셋째 줄")
        page.locator(".composer textarea").press("Shift+Enter")  # Enter alone sends here, and what was sent leaves the box
        page.locator(".composer textarea").type("넷째 줄")
        self.assertEqual(page.locator(".composer textarea").input_value(), "첫째 줄\n둘째 줄\n셋째 줄\n넷째 줄")
        after_foot_h = self.layout_snapshot(page)["foot"][3]
        self.assertGreaterEqual(after_foot_h - before_foot_h, 24)
        self.c.say(br, "작성창 확장 뒤 질문", cards=[])
        m1 = self.c.read(br)["waiting"][-1]["id"]
        self.c.reply("elm", br, [m1], "작성창 확장 뒤 답장: " + "충분히 긴 새 답장입니다. " * 6, "answered")
        page.evaluate("() => refresh()")
        page.locator(".messages .bubble", has_text="작성창 확장 뒤 답장").wait_for()
        self.assertLessEqual(self.layout_snapshot(page)["distFromBottom"], 2)

        # 2. Shrink viewport height while pinned at bottom -> new reply must still stay pinned at bottom
        page.set_viewport_size({"width": 1280, "height": 720})
        self.c.say(br, "뷰포트 축소 뒤 질문", cards=[])
        m2 = self.c.read(br)["waiting"][-1]["id"]
        self.c.reply("elm", br, [m2], "뷰포트 축소 뒤 답장: " + "또 다른 긴 답장입니다. " * 5, "answered")
        page.evaluate("() => refresh()")
        page.locator(".messages .bubble", has_text="뷰포트 축소 뒤 답장").wait_for()
        self.assertLessEqual(self.layout_snapshot(page)["distFromBottom"], 2)

        # 3. Intentional upward scroll of 30px (even 1px per tick like smooth trackpad scrolling) unpins -> growing composer & new reply must NOT snap to bottom
        page.evaluate(
            """() => new Promise((done) => {
              const sc = document.querySelector('#main .scroll');
              let left = 30;
              const step = () => {
                sc.scrollTop -= 1;
                if (--left > 0) requestAnimationFrame(step);
                else setTimeout(done, 40);
              };
              requestAnimationFrame(step);
            })"""
        )
        anchor = page.evaluate(
            """() => {
              const sc = document.querySelector('#main .scroll'), top = sc.getBoundingClientRect().top;
              const el = [...sc.querySelectorAll('[data-message]')].find((x) => x.getBoundingClientRect().bottom > top + 1);
              return [el.dataset.message, el.getBoundingClientRect().top - top];
            }"""
        )
        page.locator(".composer textarea").fill("첫째 줄\n둘째 줄\n셋째 줄\n넷째 줄\n다섯째 줄\n여섯째 줄")
        self.c.say(br, "의도적 스크롤 뒤 질문", cards=[])
        m3 = self.c.read(br)["waiting"][-1]["id"]
        self.c.reply("elm", br, [m3], "의도적 스크롤 뒤 답장: " + "이 답장은 하단으로 끌어가면 안 됩니다. " * 5, "answered")
        page.evaluate("() => refresh()")
        page.locator(".messages .bubble", has_text="의도적 스크롤 뒤 답장").wait_for(state="attached")
        snap = self.layout_snapshot(page, anchor[0])
        self.assertGreater(snap["distFromBottom"], 30)
        self.assertAlmostEqual(snap["msgRelTop"], anchor[1], delta=2)

    def test_cross_tab_panel_storage_respects_selection_and_pointer_guards(self):
        br = self.seed_walk_branch("선택보호", count=8)
        self.c.seen(br, 1 << 40)
        page = self.open_page(1280)
        page.goto(self.url + f"#chat/{br}")
        self.live(page)
        self.assertTrue(page.locator("#panel").is_visible())

        # Select ~70 chars inside a message bubble
        selected_len = page.evaluate(
            """() => {
              const b = document.querySelector('.messages .bubble');
              const range = document.createRange();
              range.selectNodeContents(b);
              const sel = getSelection();
              sel.removeAllRanges();
              sel.addRange(range);
              return String(sel).length;
            }"""
        )
        self.assertGreaterEqual(selected_len, 50)

        # Simulate cross-tab panel fold via storage event: selection MUST stay intact and redraw must defer!
        page.evaluate(
            """() => {
              localStorage.setItem('panel', 'folded');
              dispatchEvent(new StorageEvent('storage', { key: 'panel', newValue: 'folded', storageArea: localStorage }));
            }"""
        )
        page.wait_for_timeout(150)
        self.assertEqual(page.evaluate("() => String(getSelection()).length"), selected_len)
        self.assertTrue(page.locator("#panel").is_visible())

        # Clearing selection allows deferred redraw to apply cleanly
        page.evaluate("() => getSelection().removeAllRanges()")
        page.locator("#panel").wait_for(state="hidden")

        # Pointer-down guard: cross-tab open defers while pointer is pressed, applies after pointerup
        page.evaluate(
            """() => {
              dispatchEvent(new PointerEvent('pointerdown', { bubbles: true }));
              localStorage.setItem('panel', 'open');
              dispatchEvent(new StorageEvent('storage', { key: 'panel', newValue: 'open', storageArea: localStorage }));
            }"""
        )
        page.wait_for_timeout(120)
        self.assertFalse(page.locator("#panel").is_visible())
        page.evaluate("() => dispatchEvent(new PointerEvent('pointerup', { bubbles: true }))")
        page.locator("#panel").wait_for(state="visible")

    def test_late_response_after_cache_clear_cannot_repopulate_answers(self):
        br = self.seed_walk_branch("캐시세대", count=4)
        page = self.open_page(1280)
        page.goto(self.url + f"#chat/{br}")
        self.live(page)
        stale_body = page.evaluate(f"() => answers.get('chats/{br}').text")
        page.evaluate(
            """(args) => {
              const [cid, body] = args;
              const real = window.fetch.bind(window);
              let held = false;
              window.__resolveLate = null;
              window.fetch = (u, opts) => {
                if (!held && typeof u === 'string' && u.startsWith(`/api/chats/${cid}`)) {
                  held = true;
                  return new Promise((res) => {
                    window.__resolveLate = () => res(new Response(body, { status: 200, headers: { 'Content-Type': 'application/json', 'ETag': 'W/"late-after-clear"', 'X-Mark': 'z.99' } }));
                  });
                }
                return real(u, opts);
              };
            }""",
            [br, stale_body],
        )
        page.evaluate("() => { refresh(); }")
        page.wait_for_function("() => typeof window.__resolveLate === 'function'")
        page.evaluate("() => clearAnswers()")
        self.assertFalse(page.evaluate(f"() => answers.has('chats/{br}')"))
        page.evaluate("() => window.__resolveLate()")
        page.wait_for_timeout(150)
        self.assertFalse(page.evaluate(f"() => answers.has('chats/{br}')"))

    def test_early_to_live_reuses_scroll_container_so_inflight_scroll_handle_stays_attached(self):
        br_a = self.seed_walk_branch("스크롤노드가", count=24)
        br_b = self.seed_walk_branch("스크롤노드나", count=4)
        self.c.seen(br_a, 1 << 40)
        self.c.seen(br_b, 1 << 40)
        page = self.open_page(1280)
        held, holding = [], [False]
        page.route("**/api/chats/*", lambda r: held.append(r) if holding[0] and r.request.method == "GET" else r.continue_())

        page.goto(self.url + f"#chat/{br_a}")
        self.live(page)
        page.evaluate(f"() => {{ location.hash = '#chat/{br_b}'; }}")
        page.locator(".head h1", has_text="스크롤노드나").wait_for()
        self.live(page)

        held.clear()
        holding[0] = True
        page.go_back()
        page.locator("#main .scroll.early").wait_for()
        page.evaluate("() => { window.__earlyScrollEl = document.querySelector('#main .scroll'); }")

        holding[0] = False
        for r in held:
            r.continue_()
        self.live(page)

        same_node = page.evaluate("() => window.__earlyScrollEl === document.querySelector('#main .scroll') && window.__earlyScrollEl.isConnected")
        self.assertTrue(same_node)
        # Writing scrollTop = 0 through the pre-transition reference still scrolls the live container and survives refresh.
        page.evaluate("() => { window.__earlyScrollEl.scrollTop = 0; }")
        page.evaluate("() => refresh()")
        page.wait_for_function("() => !asking")
        self.assertEqual(page.evaluate("() => document.querySelector('#main .scroll').scrollTop"), 0)


RESULT = "합성 결과 요약"


if __name__ == "__main__":
    unittest.main()
