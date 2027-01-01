"""Regression tests for instant list rendering from in-memory state.

Verifies Chrome and WebKit at 390px and 1200px with the state response held or delayed,
cold first load, unseen detail loading state, stale/in-flight race guards (route & read status),
401 login redirect, offline behavior without wiping cached list, scroll/collapse/focus/layout/IME
preservation, browser back/forward, and no duplicate requests or disk cache.

Run focused:
  See the test commands in README.md.
"""

from datetime import datetime, timedelta, timezone
import re
import time
import unittest

from test_ui import Error, Page, sync_playwright

SIZES = (390, 1200)


@unittest.skipUnless(sync_playwright, "playwright is not installed")
class InstantRoute(Page):
    def engines(self):
        yield "chrome", self.browser
        try:
            webkit = self.play.webkit.launch()
        except Error:
            self.skipTest("WebKit is not installed")
        self.addCleanup(webkit.close)
        yield "webkit", webkit

    def open_ctx(self, browser, width):
        phone = width < 500
        ctx = browser.new_context(viewport={"width": width, "height": 844}, has_touch=phone, is_mobile=phone)
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        page.set_default_timeout(15000)
        errors = []
        page.on("pageerror", lambda e: "ViewTransition" in str(e) or errors.append(str(e)))
        return page, errors

    def seed_branches(self, count=30):
        ids = []
        for i in range(count):
            self.c.say("H-1", f"주제 {i}")
            m = self.c.read("H-1")["waiting"][-1]["id"]
            self.c.reply("elm", "H-1", [m], "", "noted")
            ids.append(self.c.start("elm", message=m, title=f"갈래 {i:02d}")["id"])
        target = ids[min(15, len(ids) - 1)]
        self.c.say(target, "상세 대화 확인")
        m = self.c.read(target)["waiting"][-1]["id"]
        self.c.reply("elm", target, [m], "상세 답변입니다", "answered")
        return ids, target

    def test_back_to_list_paint_is_independent_of_state_delay_and_updates_eventually(self):
        ids, target = self.seed_branches(30)
        task = self.take("진행 중인 일")
        for engine, browser in self.engines():
            for width in SIZES:
                with self.subTest(engine=engine, width=width):
                    page, errors = self.open_ctx(browser, width)
                    # Cold load #chats
                    page.goto(self.url + "#chats")
                    page.locator(".chat-row:visible").first.wait_for()
                    # Navigate to detail
                    page.evaluate(f"() => {{ location.hash = '#chat/{target}'; }}")
                    page.locator(".messages .bubble", has_text="상세 답변입니다").wait_for()

                    # Every /api/state is held until the test lets it go: whatever is painted before that did not come from the server,
                    # and no delay, however long, could have been waited for.
                    page.evaluate(
                        """() => {
                          const real = window.fetch.bind(window);
                          const gate = new Promise((open) => { window.__releaseState = open; });
                          window.__stateCalls = 0;
                          window.__stateDone = 0;
                          window.fetch = (u, opts) => {
                            if (typeof u === "string" && u.startsWith("/api/state")) {
                              window.__stateCalls += 1;
                              return gate.then(() => real(u, opts)).then((r) => { window.__stateDone += 1; return r; });
                            }
                            return real(u, opts);
                          };
                        }"""
                    )

                    # Add a new branch on the server AFTER entering detail so background revalidation must deliver it
                    new_name = f"새소식-{engine}-{width}"
                    self.below("H-1", new_name)

                    dest = "#chats"
                    selector = "main .chats .chat-row" if width < 500 else "main .home-empty"
                    if width < 500:
                        page.evaluate("() => history.back()")
                    else:
                        page.evaluate("() => { location.hash = '#chats'; }")
                    page.wait_for_function(
                        f"() => location.hash === {dest!r} && document.querySelector({selector!r})?.getBoundingClientRect().height > 0"
                    )
                    page.evaluate("() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)))")  # a frame of it

                    # Painted while the one revalidation of this route change was still held, from what was already here
                    self.assertEqual(page.evaluate("() => [window.__stateCalls, window.__stateDone]"), [1, 0])
                    self.assertEqual(page.locator("strong", has_text=new_name).count(), 0)
                    # Once let go, the server update arrives and updates the UI
                    page.evaluate("() => window.__releaseState()")
                    page.locator(".chat-row:visible strong", has_text=new_name).wait_for(timeout=5000)
                    self.assertEqual(page.evaluate("() => window.__stateCalls"), 1)
                    # Layout fits with no horizontal overflow
                    self.assertLessEqual(page.evaluate("() => document.documentElement.scrollWidth - innerWidth"), 0)
                    self.assertEqual(errors, [])

    def test_unchanged_revalidation_does_not_rebuild_list_dom_and_no_disk_cache(self):
        # `now` participates in the main screen signature at minute granularity.
        # Freeze the synthetic server clock so this is truly unchanged data.
        fixed = int(time.time())
        self.s.clock = lambda: fixed
        ids, target = self.seed_branches(30)
        for engine, browser in self.engines():
            for width in SIZES:
                with self.subTest(engine=engine, width=width):
                    page, errors = self.open_ctx(browser, width)
                    page.goto(self.url + "#chats")
                    page.locator(".chat-row:visible").first.wait_for()
                    page.evaluate(f"() => {{ location.hash = '#chat/{target}'; }}")
                    page.locator(".messages .bubble", has_text="상세 답변입니다").wait_for()
                    page.wait_for_function("() => underway === 0")

                    page.evaluate(
                        """() => {
                          const real = window.fetch.bind(window);
                          const gate = new Promise((open) => { window.__releaseState = open; });
                          window.__stateCalls = 0;
                          window.__stateDone = 0;
                          window.fetch = (u, opts) => {
                            if (typeof u === "string" && u.startsWith("/api/state")) {
                              window.__stateCalls += 1;
                              return gate.then(() => real(u, opts)).then((r) => { window.__stateDone += 1; return r; });
                            }
                            return real(u, opts);
                          };
                        }"""
                    )

                    if width < 500:
                        page.go_back()
                        page.locator("main .chats .chat-row").first.wait_for()
                        page.evaluate("() => { window.__rowRef = document.querySelector('main .chats .chat-row'); }")
                    else:
                        page.evaluate("() => { location.hash = '#chats'; }")
                        page.locator("main .home-empty").wait_for()
                        page.evaluate("() => { window.__sideRef = document.querySelector('#chats .chat-row'); window.__mainRef = document.querySelector('main .home-empty'); }")

                    # Capture the instant paint while revalidation is held, then
                    # wait for the application's response processing, not a timer.
                    page.wait_for_function("() => window.__stateCalls === 1")
                    self.assertEqual(page.evaluate("() => window.__stateDone"), 0)
                    page.evaluate("() => { window.__beforeNow = state.now; window.__beforeDrawn = drawn; window.__releaseState(); }")
                    page.wait_for_function("() => window.__stateDone === 1")
                    page.evaluate("async () => { await newest; }")
                    self.assertTrue(page.evaluate("() => state.now === window.__beforeNow && drawn === window.__beforeDrawn"))
                    if width < 500:
                        self.assertTrue(page.evaluate("() => window.__rowRef.isConnected && document.querySelector('main .chats .chat-row') === window.__rowRef"))
                    else:
                        self.assertTrue(page.evaluate("() => window.__sideRef.isConnected && document.querySelector('#chats .chat-row') === window.__sideRef"))
                        self.assertTrue(page.evaluate("() => window.__mainRef.isConnected && document.querySelector('main .home-empty') === window.__mainRef"))

                    self.assertEqual(page.evaluate("() => window.__stateCalls"), 1)
                    # Verify no state payload or message text persisted to localStorage/sessionStorage
                    stored = page.evaluate("() => JSON.stringify([Object.entries(localStorage), Object.entries(sessionStorage)])")
                    self.assertNotIn("상세 답변입니다", stored)
                    self.assertNotIn("갈래 15", stored)
                    self.assertEqual(errors, [])

    def test_cold_first_load_waits_and_unseen_detail_uses_safe_loading_state(self):
        ids, target = self.seed_branches(5)
        other = ids[2]
        self.c.say(other, "다른 갈래 질문")
        m = self.c.read(other)["waiting"][-1]["id"]
        self.c.reply("elm", other, [m], "다른 갈래 답변", "answered")
        task = self.take("작업 상세 테스트")

        for engine, browser in self.engines():
            for width in SIZES:
                with self.subTest(engine=engine, width=width):
                    page, errors = self.open_ctx(browser, width)
                    # Cold first load with held /api/state must wait (no fake list before response)
                    page.add_init_script(
                        """(() => {
                          const real = window.fetch.bind(window);
                          window.__coldStateDone = false;
                          window.__releaseCold = null;
                          window.fetch = (u, opts) => {
                            if (typeof u === "string" && u.startsWith("/api/state") && !window.__coldStateDone) {
                              return new Promise((res) => {
                                window.__releaseCold = () => res(real(u, opts).then((r) => { window.__coldStateDone = true; return r; }));
                              });
                            }
                            return real(u, opts);
                          };
                        })();"""
                    )
                    page.goto(self.url + "#chats", wait_until="domcontentloaded")
                    page.wait_for_function("() => typeof window.__releaseCold === 'function'")
                    page.wait_for_timeout(120)
                    self.assertEqual(page.locator(".chat-row:visible").count(), 0)
                    page.evaluate("() => window.__releaseCold()")
                    page.locator(".chat-row:visible").first.wait_for()
                    self.assertTrue(page.evaluate("() => window.__coldStateDone"))

                    # Open detail A
                    page.evaluate(f"() => {{ location.hash = '#chat/{target}'; }}")
                    page.locator(".messages .bubble", has_text="상세 답변입니다").wait_for()

                    # Delay detail fetches for unseen detail B and task
                    page.evaluate(
                        """() => {
                          const real = window.fetch.bind(window);
                          window.fetch = (u, opts) => {
                            if (typeof u === "string" && (u.startsWith("/api/chats/") || u.startsWith("/api/tasks/"))) {
                              return new Promise((res) => setTimeout(() => res(real(u, opts)), 500));
                            }
                            return real(u, opts);
                          };
                        }"""
                    )

                    # Navigate to detail B: it may have been prefetched, otherwise it must use the safe loading state.
                    page.evaluate(f"() => {{ location.hash = '#chat/{other}'; }}")
                    page.locator("main .scroll.early, main .calm").first.wait_for()
                    self.assertEqual(page.locator(".messages .bubble", has_text="상세 답변입니다").count(), 0)
                    self.assertEqual(page.locator("main .composer [type=submit]:not([disabled])").count(), 0)
                    # Then detail B arrives
                    page.locator("main .scroll.early").wait_for(state="detached")
                    page.locator(".messages .bubble", has_text="다른 갈래 답변").wait_for()

                    # Navigate to unseen task: must clear chat B and show safe loading state, then task
                    page.evaluate(f"() => {{ location.hash = '#task/{task}'; }}")
                    page.locator("main .calm", has_text="불러오는 중…").wait_for()
                    self.assertEqual(page.locator(".messages .bubble", has_text="다른 갈래 답변").count(), 0)
                    page.locator(".head h1", has_text="작업 상세 테스트").wait_for()
                    self.assertEqual(errors, [])

    def test_stale_inflight_detail_never_paints_wrong_route_or_marks_read(self):
        ids, target = self.seed_branches(6)
        unread_chat = ids[3]
        self.c.contact("elm", "notice", "안읽은 소식", "미확인 메시지", "")
        # Put unread assistant reply directly in unread_chat
        self.c.say(unread_chat, "질문")
        m = self.c.read(unread_chat)["waiting"][-1]["id"]
        self.c.reply("elm", unread_chat, [m], "아직 안 읽은 답장", "answered")
        before_unread = next(c["unread"] for c in self.c.state()["chats"] if c["id"] == unread_chat)
        self.assertGreater(before_unread, 0)

        for engine, browser in self.engines():
            with self.subTest(engine=engine):
                page, errors = self.open_ctx(browser, 390)
                page.goto(self.url + "#chats")
                page.locator(".chat-row:visible").first.wait_for()

                # Hold /api/chats/<unread_chat> with manual gate and record any /api/seen calls
                page.evaluate(
                    """(cid) => {
                      const real = window.fetch.bind(window);
                      window.__seenCalls = [];
                      window.__releaseDetail = null;
                      window.fetch = (u, opts) => {
                        if (typeof u === "string" && u.startsWith("/api/seen/")) window.__seenCalls.push(u);
                        if (typeof u === "string" && u.startsWith(`/api/chats/${cid}`)) {
                          return new Promise((res) => { window.__releaseDetail = () => res(real(u, opts)); });
                        }
                        return real(u, opts);
                      };
                    }""",
                    unread_chat,
                )

                # Enter unread_chat (shows loading or what was warmed, detail in flight)
                page.evaluate(f"() => {{ location.hash = '#chat/{unread_chat}'; }}")
                page.locator("main .scroll.early, main .calm").first.wait_for()
                page.wait_for_function("() => typeof window.__releaseDetail === 'function'")

                # Immediately go back to #chats before detail responds
                page.go_back()
                page.locator("main .chats .chat-row").first.wait_for()

                # Now release the stale in-flight detail response
                page.evaluate("() => window.__releaseDetail()")
                page.wait_for_timeout(200)

                # Must still be on #chats, NOT overwritten by unread_chat, and NO /api/seen sent
                self.assertEqual(page.evaluate("() => location.hash"), "#chats")
                self.assertGreater(page.locator("main .chats .chat-row").count(), 0)
                self.assertEqual(page.locator(".messages").count(), 0)
                self.assertEqual(page.evaluate("() => window.__seenCalls"), [])
                after_unread = next(c["unread"] for c in self.c.state()["chats"] if c["id"] == unread_chat)
                self.assertEqual(after_unread, before_unread)

                # Also verify microtask race: detail resolves right after sync location.hash change before hashchange fires
                # Must not throw "Chaining cycle detected for promise" or mark read
                page.evaluate(
                    """(cid) => {
                      const real = window.fetch.bind(window);
                      window.__releaseRace = null;
                      window.fetch = (u, opts) => {
                        if (typeof u === "string" && u.startsWith("/api/seen/")) window.__seenCalls.push(u);
                        if (typeof u === "string" && u.startsWith(`/api/chats/${cid}`)) {
                          return new Promise((res) => { window.__releaseRace = () => res(real(u, opts)); });
                        }
                        return real(u, opts);
                      };
                    }""",
                    unread_chat,
                )
                page.evaluate(f"() => {{ location.hash = '#chat/{unread_chat}'; }}")
                page.wait_for_function("() => typeof window.__releaseRace === 'function'")
                # Change hash synchronously and resolve in-flight promise in the same turn (before hashchange fires)
                page.evaluate("() => { location.hash = '#chats'; window.__releaseRace(); }")
                page.locator("main .chats .chat-row").first.wait_for()
                page.wait_for_timeout(200)
                self.assertEqual(page.evaluate("() => location.hash"), "#chats")
                self.assertEqual(page.locator(".messages").count(), 0)
                self.assertEqual(page.evaluate("() => window.__seenCalls"), [])
                self.assertEqual(errors, [])

    def test_401_on_background_revalidation_redirects_to_login(self):
        _, target = self.seed_branches(4)
        for engine, browser in self.engines():
            with self.subTest(engine=engine):
                page, errors = self.open_ctx(browser, 390)
                page.goto(self.url + "#chats")
                page.locator(".chat-row:visible").first.wait_for()
                page.evaluate(f"() => {{ location.hash = '#chat/{target}'; }}")
                page.locator(".messages .bubble", has_text="상세 답변입니다").wait_for()
                # Let initial seen/state settle so only the post-back background revalidation hits 401
                page.wait_for_function("() => !underway && !asking && !prefetching && !prefetchQueue.size")

                # Expire session for revalidation before returning to #chats
                self.web._logged_in = lambda request: request.url.path == "/api/wait"
                try:
                    page.go_back()
                    page.wait_for_url("**/login", timeout=5000)
                    self.assertTrue(page.url.endswith("/login"))
                finally:
                    self.web._logged_in = lambda request: True
                self.assertEqual(errors, [])

    def test_offline_back_keeps_cached_list_and_marks_not_fresh_and_stale_error_ignored(self):
        ids, target = self.seed_branches(8)
        unseen = ids[4]
        for engine, browser in self.engines():
            with self.subTest(engine=engine):
                page, errors = self.open_ctx(browser, 390)
                page.goto(self.url + "#chats")
                page.locator(".chat-row:visible").first.wait_for()
                page.evaluate(f"() => {{ location.hash = '#chat/{target}'; }}")
                page.locator(".messages .bubble", has_text="상세 답변입니다").wait_for()

                # Every branch is warmed after the list is read; wait until that is over, so what is kept does not depend on timing
                page.wait_for_function("(p) => answers.has(p) && !prefetching && !prefetchQueue.size", arg=f"chats/{unseen}")

                # Simulate offline network failure on /api/state and detail
                page.route("**/api/**", lambda route: route.abort())
                page.go_back()
                # Cached list renders immediately and is NOT wiped by failed /api/state
                page.locator("main .chats .chat-row").first.wait_for()
                page.locator("body.offline").wait_for()
                self.assertGreaterEqual(page.locator("main .chats .chat-row").count(), 8)
                self.assertEqual(page.locator("main .calm", has_text="연결하지 못했어요.").count(), 0)

                # An unseen detail that was warmed opens as what was read before: its own, and nothing is sent from it
                page.evaluate(f"() => {{ location.hash = '#chat/{unseen}'; }}")
                page.locator("main .scroll.early .early-status").wait_for()
                page.locator("main .head", has_text="갈래 04").wait_for()
                self.assertEqual(page.locator(".messages .bubble", has_text="상세 답변입니다").count(), 0)
                self.assertTrue(page.locator("main .composer [type=submit]").is_disabled())
                page.go_back()
                page.locator("main .chats .chat-row").first.wait_for()

                # One that is not kept shows the error (not old detail)
                page.evaluate("(p) => answers.delete(p)", f"chats/{unseen}")
                page.evaluate(f"() => {{ location.hash = '#chat/{unseen}'; }}")
                page.locator("main .calm", has_text="연결하지 못했어요.").wait_for()
                self.assertEqual(page.locator(".messages .bubble", has_text="상세 답변입니다").count(), 0)

                # Browser back returns to cached #chats, still marked offline (does not pretend fresh)
                page.go_back()
                page.locator("main .chats .chat-row").first.wait_for()
                self.assertTrue(page.locator("body.offline").count() == 1)

                # Come back online: stale failure from another route must not mark offline, and fresh poll clears offline
                page.unroute("**/api/**")
                page.evaluate("() => refresh()")
                page.wait_for_function("() => !document.body.classList.contains('offline')")

                # Verify a stale network failure from an abandoned detail does NOT set offline or wipe #chats
                page.evaluate(
                    """(cid) => {
                      const real = window.fetch.bind(window);
                      window.__failDetail = null;
                      window.__backStateDone = 0;
                      window.__countingBack = false;
                      window.fetch = (u, opts) => {
                        if (typeof u === "string" && u.startsWith(`/api/chats/${cid}`)) {
                          return new Promise((_, rej) => { window.__failDetail = () => rej(new TypeError("offline")); });
                        }
                        if (typeof u === "string" && u.startsWith("/api/state") && window.__countingBack) {
                          return real(u, opts).then((r) => { window.__backStateDone += 1; return r; });
                        }
                        return real(u, opts);
                      };
                    }""",
                    unseen,
                )
                page.evaluate(f"() => {{ location.hash = '#chat/{unseen}'; }}")
                page.wait_for_function("() => typeof window.__failDetail === 'function'")
                page.evaluate("() => { window.__countingBack = true; }")
                page.go_back()
                page.locator("main .chats .chat-row").first.wait_for()
                page.wait_for_function("() => window.__backStateDone >= 1")
                page.evaluate("() => window.__failDetail()")
                page.wait_for_timeout(150)
                self.assertFalse(page.evaluate("() => document.body.classList.contains('offline')"))
                self.assertGreaterEqual(page.locator("main .chats .chat-row").count(), 8)
                self.assertEqual(errors, [])

    def test_scroll_collapse_focus_back_forward_desktop_and_ime_draft_preserved(self):
        # Build nested tree with 30 branches so list scrolls well on 390px and 1200px
        ids = self.grow(
            *(f"상단{i:02d}" for i in range(10)),
            "접을갈래",
            *((f"하위{i}", "접을갈래") for i in range(4)),
            *(f"하단{i:02d}" for i in range(16)),
        )
        mid = ids["하단05"]
        self.c.say(mid, "중간 갈래")
        m = self.c.read(mid)["waiting"][-1]["id"]
        self.c.reply("elm", mid, [m], "중간 답변", "answered")

        for engine, browser in self.engines():
            # Mobile 390px: scroll, collapse, keyboard focus, back/forward, draft preservation
            with self.subTest(engine=engine, width=390):
                page, errors = self.open_ctx(browser, 390)
                page.goto(self.url + "#chats")
                page.locator(".chat-row:visible").first.wait_for()

                # Collapse a parent branch
                fold_btn = page.locator(f'.arrow[data-fold="{ids["접을갈래"]}"]:visible')
                fold_btn.click()
                self.assertEqual(fold_btn.get_attribute("aria-expanded"), "false")
                self.assertEqual(page.locator("main .chats strong", has_text="하위0").count(), 0)

                # Scroll down and navigate via keyboard Enter on a branch link
                link = page.locator(f'main .chat-row[href="#chat/{mid}"]')
                link.evaluate("e => e.scrollIntoView({ block: 'center' })")  # in view first, or focusing it would move the list
                page.evaluate("() => { document.querySelector('main .scroll').scrollTop -= 40; }")  # not where a browser puts it by itself
                link.focus()
                saved_scroll = page.evaluate("() => document.querySelector('main .scroll').scrollTop")
                self.assertGreater(saved_scroll, 200)
                page.keyboard.press("Enter")
                page.locator(".messages .bubble", has_text="중간 답변").wait_for()

                # Type a draft in composer (and simulate Korean composition on Chrome)
                box = page.locator(f'[data-key="say/{mid}"]')
                box.fill("작성 중 초안")

                # Delay /api/state to verify instant restore happens before server response
                page.evaluate(
                    """() => {
                      const real = window.fetch.bind(window);
                      window.__stateDone = 0;
                      window.fetch = (u, opts) => {
                        if (typeof u === "string" && u.startsWith("/api/state")) {
                          return new Promise((res) => setTimeout(() => res(real(u, opts).then((r) => { window.__stateDone += 1; return r; })), 300));
                        }
                        return real(u, opts);
                      };
                    }"""
                )

                # Browser back -> instant list with scroll, collapse, and focus preserved
                page.go_back()
                page.locator("main .chats .chat-row").first.wait_for()
                self.assertEqual(page.evaluate("() => window.__stateDone"), 0)
                restored_scroll = page.evaluate("() => document.querySelector('main .scroll').scrollTop")
                self.assertAlmostEqual(restored_scroll, saved_scroll, delta=2)
                self.assertEqual(page.locator(f'.arrow[data-fold="{ids["접을갈래"]}"]:visible').get_attribute("aria-expanded"), "false")
                self.assertEqual(page.locator("main .chats strong", has_text="하위0").count(), 0)
                self.assertEqual(page.evaluate("() => document.activeElement?.getAttribute('href')"), f"#chat/{mid}")

                # Wait for background state revalidation and ensure scroll/collapse/focus remain intact
                page.wait_for_function("() => window.__stateDone === 1")
                self.assertAlmostEqual(page.evaluate("() => document.querySelector('main .scroll').scrollTop"), saved_scroll, delta=2)
                self.assertEqual(page.evaluate("() => document.activeElement?.getAttribute('href')"), f"#chat/{mid}")

                # Browser forward -> back to detail, draft preserved
                page.go_forward()
                page.locator(".messages .bubble", has_text="중간 답변").wait_for()
                self.assertEqual(page.locator(f'[data-key="say/{mid}"]').input_value(), "작성 중 초안")
                if engine == "chrome":
                    # Active Korean IME composition on detail is preserved on same-chat message anchor jump
                    cdp = page.context.new_cdp_session(page)
                    box = page.locator(f'[data-key="say/{mid}"]')
                    box.focus()
                    cdp.send("Input.imeSetComposition", {"text": "ㅎ", "selectionStart": 1, "selectionEnd": 1})
                    first_msg = self.c.show(mid)["messages"][0]["id"]
                    page.evaluate(f"() => {{ window.__heldBox = document.querySelector('[data-key=\"say/{mid}\"]'); location.hash = '#chat/{mid}/{first_msg}'; }}")
                    self.until(True, lambda: page.evaluate("() => shown === route().key && !asking"))
                    self.assertTrue(page.evaluate("() => window.__heldBox.isConnected && document.activeElement === window.__heldBox"))
                    cdp.send("Input.insertText", {"text": "한"})
                self.assertLessEqual(page.evaluate("() => document.documentElement.scrollWidth - innerWidth"), 0)
                self.assertEqual(errors, [])

                # Verify #task -> #chats back on 390px also paints instantly and preserves #chats scroll
                page, errors = self.open_ctx(browser, 390)
                page.goto(self.url + "#chats")
                page.locator("main .chats .chat-row").first.wait_for()
                target_row = page.locator(f'main .chats .chat-row[href="#chat/{mid}"]')
                target_row.scroll_into_view_if_needed()
                page.evaluate("() => { document.querySelector('main .scroll').scrollTop = 220; }")
                target_row.evaluate("e => e.focus({ preventScroll: true })")
                list_scroll = page.evaluate("() => document.querySelector('main .scroll').scrollTop")
                self.assertGreater(list_scroll, 100)
                page.evaluate(f"() => {{ location.hash = '#task/{self.take('작업 복귀 확인')}'; }}")
                page.locator(".head h1", has_text="작업 복귀 확인").wait_for()
                page.evaluate(
                    """() => {
                      const real = window.fetch.bind(window);
                      window.__stateDone = 0;
                      window.fetch = (u, opts) => {
                        if (typeof u === "string" && u.startsWith("/api/state")) {
                          return new Promise((res) => setTimeout(() => res(real(u, opts).then((r) => { window.__stateDone += 1; return r; })), 350));
                        }
                        return real(u, opts);
                      };
                    }"""
                )
                page.evaluate("() => history.back()")
                page.locator("main .chats .chat-row").first.wait_for()
                self.assertEqual(page.evaluate("() => window.__stateDone"), 0)
                self.assertAlmostEqual(page.evaluate("() => document.querySelector('main .scroll').scrollTop"), list_scroll, delta=2)
                self.assertEqual(page.evaluate("() => document.activeElement?.getAttribute('href')"), f"#chat/{mid}")
                page.wait_for_function("() => window.__stateDone === 1")
                self.assertAlmostEqual(page.evaluate("() => document.querySelector('main .scroll').scrollTop"), list_scroll, delta=2)
                self.assertEqual(errors, [])

            # Desktop 1200px: sidebar scroll and collapse preserved across transitions
            with self.subTest(engine=engine, width=1200):
                page, errors = self.open_ctx(browser, 1200)
                page.goto(self.url + "#chats")
                page.locator("#chats .chat-row").first.wait_for()
                page.locator(f'#chats .arrow[data-fold="{ids["접을갈래"]}"]').click()
                link = page.locator(f'#chats .chat-row[href="#chat/{mid}"]')
                link.evaluate("e => e.scrollIntoView({ block: 'center' })")  # in view first, or clicking it would move the list
                page.evaluate("() => { document.getElementById('chats').scrollTop -= 40; }")
                side_scroll = page.evaluate("() => document.getElementById('chats').scrollTop")
                self.assertGreater(side_scroll, 150)

                link.click()
                page.locator(".messages .bubble", has_text="중간 답변").wait_for()
                self.assertAlmostEqual(page.evaluate("() => document.getElementById('chats').scrollTop"), side_scroll, delta=2)
                self.assertEqual(page.locator(f'#chats .arrow[data-fold="{ids["접을갈래"]}"]').get_attribute("aria-expanded"), "false")

                page.evaluate("() => { location.hash = '#chats'; }")
                page.locator("main .home-empty").wait_for()
                self.assertAlmostEqual(page.evaluate("() => document.getElementById('chats').scrollTop"), side_scroll, delta=2)
                self.assertEqual(page.locator(f'#chats .arrow[data-fold="{ids["접을갈래"]}"]').get_attribute("aria-expanded"), "false")
                self.assertLessEqual(page.evaluate("() => document.documentElement.scrollWidth - innerWidth"), 0)
                self.assertEqual(errors, [])

    HOLD = """() => {
      const real = window.fetch.bind(window), held = [];
      window.fetch = (u, opts) => (u === "/api/state" ? real(u, opts).then((r) => new Promise((go) => held.push(() => go(r)))) : real(u, opts));
      window.__held = held;
      window.__let = () => held.splice(0).forEach((go) => go());
    }"""

    def test_a_row_held_down_while_the_answer_arrives_still_opens(self):
        ids, target = self.seed_branches(8)
        for engine, browser in self.engines():
            with self.subTest(engine=engine):
                page, errors = self.open_ctx(browser, 390)
                page.goto(self.url + "#chats")
                page.locator(".chat-row:visible").first.wait_for()
                page.evaluate(f"() => {{ location.hash = '#chat/{target}'; }}")
                page.locator(".messages .bubble", has_text="상세 답변입니다").wait_for()
                page.evaluate(self.HOLD)
                name = f"그사이 갈래 {engine}"
                self.below("H-1", name)
                page.go_back()
                page.wait_for_function("() => window.__held.length > 0")
                row = page.locator(f'main .chat-row[href="#chat/{ids[1]}"]')
                at = row.bounding_box()
                page.mouse.move(at["x"] + 60, at["y"] + 12)
                page.mouse.down()
                page.evaluate("() => window.__let()")
                page.wait_for_timeout(80)
                self.assertEqual(page.locator("main .chat-row strong", has_text=name).count(), 0)  # not under the finger
                page.mouse.up()
                page.wait_for_function(f"() => location.hash === '#chat/{ids[1]}'")
                self.assertEqual(errors, [])

    def test_what_was_just_accepted_is_never_shown_as_still_to_do(self):
        for engine, browser in self.engines():
            with self.subTest(engine=engine):
                task = self.result(f"수락할 일 {engine}", "결과")
                page, errors = self.open_ctx(browser, 390)
                page.goto(self.url + "#chats")
                page.locator("main .turn-assist .turn-row").wait_for()
                page.evaluate(f"() => {{ location.hash = '#chat/H-1/R-{task}'; }}")
                button = page.locator(f"#ask-R-{task} button", has_text="수락하고 끝내기")
                button.wait_for()
                page.wait_for_function("() => !asking")
                page.evaluate(self.HOLD)
                button.click()
                page.locator("#toast", has_text="수락했어요").wait_for()
                page.evaluate("() => { location.hash = '#chats'; }")
                page.wait_for_timeout(120)
                self.assertEqual(page.locator("main .turn-assist").count(), 0)
                page.evaluate("() => window.__let()")
                page.locator("main .chats").wait_for()
                self.assertEqual(page.locator("main .turn-assist").count(), 0)
                self.assertEqual(errors, [])


if __name__ == "__main__" and sync_playwright:
    unittest.main()
