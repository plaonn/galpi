"""Synthetic browser checks for the conversation cache contract."""

import time

import httpx
import test_ui


class CacheContract(test_ui.Page):
    def test_unverified_links_do_not_navigate_when_tapped(self):
        self.c.state()
        other = self.below("H-1", "합성 터치 갈래")
        self.c.say("H-1", "합성 [터치 링크](https://example.invalid/touch)", cards=[])
        for engine in ("chromium", "webkit"):
            browser = getattr(self.play, engine).launch()
            try:
                for width in (344, 390, 700):
                    with self.subTest(engine=engine, width=width):
                        context = browser.new_context(viewport={"width": width, "height": 844}, has_touch=True)
                        try:
                            page = context.new_page()
                            pending, hold, posts = [], [False], []
                            page.on("request", lambda r: posts.append(r.url) if r.method == "POST" else None)
                            page.route("**/api/chats/H-1", lambda r: pending.append(r) if hold[0] else r.continue_())
                            page.goto(self.url + "#chat/H-1")
                            page.locator(".composer [type=submit]:not([disabled])").wait_for()
                            page.evaluate("id => location.hash = '#chat/' + id", other)
                            page.locator(".head h1", has_text="합성 터치 갈래").wait_for()
                            page.locator(".composer [type=submit]:not([disabled])").wait_for()
                            hold[0] = True
                            posts.clear()
                            page.evaluate("() => location.hash = '#chat/H-1'")
                            page.locator(".scroll.early").wait_for()
                            page.locator(".scroll.early .bubble a").first.tap(timeout=5000)
                            self.assertTrue(page.url.endswith("#chat/H-1"))
                            self.assertEqual(posts, [])
                        finally:
                            hold[0] = False
                            for request in pending:
                                request.continue_()
                            context.close()
            finally:
                browser.close()

    def test_message_preview_matches_live_at_fold_widths(self):
        self.c.state()
        other = self.below("H-1", "합성 갈래")
        self.c.say("H-1", "합성 [링크](https://example.invalid/a)와 읽음 확인 " * 3, cards=[])
        for engine in ("chromium", "webkit"):
            browser = getattr(self.play, engine).launch()
            try:
                for width in (344, 390, 700):
                    with self.subTest(engine=engine, width=width):
                        context = browser.new_context(viewport={"width": width, "height": 844}, has_touch=width < 500, is_mobile=width < 500)
                        try:
                            page = context.new_page()
                            page.set_default_timeout(15000)
                            pending, hold = [], [False]
                            page.route("**/api/chats/*", lambda r: pending.append(r) if hold[0] else r.continue_())
                            page.goto(self.url + "#chat/H-1")
                            page.locator(".composer [type=submit]:not([disabled])").wait_for()
                            snapshot = """() => {
                              const m = [...document.querySelectorAll('.messages .message')].find(e => e.textContent.includes('합성 링크'));
                              const b = m.querySelector('.bubble'), r = m.getBoundingClientRect();
                              return { height: r.height, text: m.innerText, links: b.querySelectorAll('a').length };
                            }"""
                            live = page.evaluate(snapshot)
                            page.evaluate("id => location.hash = '#chat/' + id", other)
                            page.locator(".head h1", has_text="합성 갈래").wait_for()
                            page.locator(".composer [type=submit]:not([disabled])").wait_for()
                            hold[0] = True
                            page.evaluate("() => location.hash = '#chat/H-1'")
                            page.locator(".scroll.early").wait_for()
                            cached = page.evaluate(snapshot)
                            self.assertEqual(cached["links"], live["links"])
                            self.assertIn("아직 안 읽음", cached["text"])
                            self.assertAlmostEqual(cached["height"], live["height"], delta=1)
                            self.assertEqual(page.locator(".scroll.early a[href], .scroll.early button:not([disabled])").count(), 0)
                        finally:
                            hold[0] = False
                            for request in pending:
                                request.continue_()
                            context.close()
            finally:
                browser.close()

    def test_offscreen_new_messages_are_cached_without_marking_seen(self):
        self.c.state()
        branches = [self.below("H-1", name) for name in ("합성 하나", "합성 둘")]
        context = self.browser.new_context(viewport={"width": 390, "height": 844})
        self.addCleanup(context.close)
        page = context.new_page()
        seen = []
        page.on("request", lambda request: seen.append(request.url) if "/api/seen/" in request.url else None)
        page.goto(self.url + "#chat/H-1")
        page.locator(".composer [type=submit]:not([disabled])").wait_for()
        before = {branch: self.c.show(branch)["chat"]["read"] for branch in branches}
        for branch in branches:
            self.c.say(branch, "합성 요청", cards=[])
            message = self.c.read(branch)["waiting"][-1]["id"]
            self.c.reply("elm", branch, [message], "합성 새 답변", "answered")
        page.wait_for_function("ids => ids.every(id => chat(id)?.unread > 0)", arg=branches, timeout=15000)
        page.wait_for_function("ids => ids.every(id => answers.get(`chats/${id}`)?.text.includes('합성 새 답변'))", arg=branches, timeout=15000)
        self.assertEqual(before, {branch: self.c.show(branch)["chat"]["read"] for branch in branches})
        self.assertFalse(any(any(branch in url for branch in branches) for url in seen))

    def test_http_delta_reconstructs_current_view_without_seen(self):
        self.c.state()
        branch = self.below("H-1", "합성 델타")
        for n in range(20):
            self.c.say(branch, f"합성 {n} " + "긴 글 " * 50, cards=[])
        headers = {"X-Chat-Delta": "1", "X-Step-Homes": "1"}
        url = self.url + f"api/chats/{branch}"
        first = httpx.get(url, headers=headers)
        self.assertEqual(first.status_code, 200)
        before = first.json()
        read = before["chat"]["read"]
        self.c.say(branch, "새로운 합성 글", cards=[])
        delta = httpx.get(url, headers=headers | {"If-None-Match": first.headers["etag"]})
        self.assertEqual(delta.headers.get("x-chat-delta"), "1")
        patch = delta.json()
        messages = {m["id"]: m for m in before["messages"]}
        messages.update({m["id"]: m for m in patch["messages"]["set"]})
        for key in patch["remove"]:
            before.pop(key)
        before.update(patch["set"])
        before["messages"] = [messages[i] for i in patch["messages"]["order"]]
        current = httpx.get(url, headers={"X-Step-Homes": "1"}).json()
        before.pop("now", None)
        current.pop("now", None)
        self.assertEqual(before, current)
        self.assertEqual(current["chat"]["read"], read)

    def test_cached_view_rejects_changed_owner_and_hidden_actor(self):
        self.c.state()
        self.c.say("H-1", "합성 본문", cards=[])
        page = self.browser.new_page()
        self.addCleanup(page.close)
        page.goto(self.url + "#chat/H-1")
        page.locator(".composer [type=submit]:not([disabled])").wait_for()
        result = page.evaluate("""() => {
          const row = chat('H-1'), old = row.who, hidden = state.hidden;
          row.who = 'synthetic-new-owner';
          const wrongOwner = remembered({screen:'chat', id:'H-1', key:'chat/H-1'});
          row.who = old; state.hidden = [old];
          const concealed = remembered({screen:'chat', id:'H-1', key:'chat/H-1'});
          state.hidden = hidden;
          return [wrongOwner, concealed];
        }""")
        self.assertEqual(result, [None, None])

    def test_offscreen_assistant_receipt_refreshes_without_user_seen(self):
        self.c.state()
        branch = self.below("H-1", "합성 읽음")
        self.c.say(branch, "읽어야 할 합성 말", cards=[])
        context = self.browser.new_context(viewport={"width": 390, "height": 844})
        self.addCleanup(context.close)
        page = context.new_page()
        page.goto(self.url + "#chat/H-1")
        page.locator(".composer [type=submit]:not([disabled])").wait_for()
        page.wait_for_function("id => answers.has(`chats/${id}`)", arg=branch)
        read_before = self.c.show(branch)["chat"]["read"]
        self.c.read(branch, me="elm")
        page.wait_for_function("id => JSON.parse(answers.get(`chats/${id}`).text).messages.some(m => m.text === '읽어야 할 합성 말' && m.read)", arg=branch, timeout=15000)
        self.assertEqual(self.c.show(branch)["chat"]["read"], read_before)

    def test_only_changed_offscreen_branch_is_refetched(self):
        self.c.state()
        changed, quiet = [self.below("H-1", name) for name in ("합성 변경", "합성 그대로")]
        for branch in (changed, quiet):
            self.c.say(branch, "기존 합성 말", cards=[])
        page = self.browser.new_page()
        self.addCleanup(page.close)
        requests = []
        page.on("request", lambda r: requests.append(r.url) if r.headers.get("x-background") == "1" else None)
        page.goto(self.url + "#chat/H-1")
        page.locator(".composer [type=submit]:not([disabled])").wait_for()
        page.wait_for_function("ids => ids.every(id => answers.has(`chats/${id}`)) && !prefetching && !prefetchQueue.size", arg=[changed, quiet])
        requests.clear()
        self.c.say(changed, "새 합성 변경", cards=[])
        page.wait_for_function("id => answers.get(`chats/${id}`)?.text.includes('새 합성 변경')", arg=changed, timeout=15000)
        page.wait_for_function("() => !prefetching && !prefetchQueue.size")
        self.assertTrue(any(url.endswith("/" + changed) for url in requests))
        self.assertFalse(any(url.endswith("/" + quiet) for url in requests))

    def test_cached_history_window_is_updated_without_losing_older_messages(self):
        self.c.state()
        branch = self.below("H-1", "합성 이력")
        ident = int(branch[2:])
        self.s._run(lambda db, now: db.executemany(
            "INSERT INTO messages(chat,sender,text,at) VALUES(?,?,?,?)",
            [(ident, "elm", f"합성 이력 {i}", now) for i in range(320)]))
        first = self.c.show(branch)["messages"][0]["id"]
        path = f"chats/{branch}?since={first - 10}"
        page = self.browser.new_page()
        self.addCleanup(page.close)
        seen = []
        page.on("request", lambda r: seen.append(r.url) if "/api/seen/" in r.url else None)
        page.goto(self.url + "#chat/H-1")
        page.locator(".composer [type=submit]:not([disabled])").wait_for()
        page.evaluate("path => api(path)", path)
        original = page.evaluate("path => JSON.parse(answers.get(path).text).messages[0].id", path)
        self.c.say(branch, "합성 이력 새 말", cards=[])
        page.wait_for_function("path => answers.get(path)?.text.includes('합성 이력 새 말')", arg=path, timeout=15000)
        updated = page.evaluate("path => JSON.parse(answers.get(path).text).messages[0].id", path)
        self.assertEqual(updated, original)
        self.assertFalse(any(branch in url for url in seen))

    def test_changed_branch_precedes_waiting_cold_branches(self):
        self.c.state()
        branches = [self.below("H-1", f"합성 대기 {n}") for n in range(5)]
        page = self.browser.new_page()
        self.addCleanup(page.close)
        page.add_init_script("""(() => {
          const real = fetch.bind(window); window.__backgroundCalls = [];
          window.fetch = (url, opts) => {
            if (opts?.headers?.['X-Background'] === '1') {
              window.__backgroundCalls.push(url);
              if (window.__backgroundCalls.length === 1)
                return new Promise(resolve => { window.__releaseBackground = () => resolve(real(url, opts)); });
            }
            return real(url, opts);
          };
        })()""")
        page.goto(self.url + "#chat/H-1")
        page.locator(".composer [type=submit]:not([disabled])").wait_for()
        page.wait_for_function("() => typeof window.__releaseBackground === 'function'")
        changed = branches[-1]
        self.c.say(changed, "우선할 합성 변경", cards=[])
        page.wait_for_function("id => chat(id)?.last?.text?.includes('우선할 합성 변경')", arg=changed, timeout=15000)
        self.assertEqual(page.evaluate("() => window.__backgroundCalls.length"), 1)
        page.evaluate("() => window.__releaseBackground()")
        page.wait_for_function("() => window.__backgroundCalls.length >= 2")
        second = page.evaluate("() => window.__backgroundCalls[1]")
        self.assertTrue(second.endswith("/" + changed), second)

    def test_eviction_does_not_let_an_older_response_return_to_cache(self):
        self.c.state()
        self.c.say("H-1", "합성 이전 응답", cards=[])
        page = self.browser.new_page()
        self.addCleanup(page.close)
        page.goto(self.url + "#chat/H-1")
        page.locator(".composer [type=submit]:not([disabled])").wait_for()
        page.evaluate("""() => {
          const body = answers.get('chats/H-1').text, real = fetch.bind(window); let held = false;
          window.fetch = (url, opts) => {
            if (!held && url === '/api/chats/H-1') {
              held = true;
              return new Promise(resolve => { window.__releaseOld = () => resolve(new Response(body, {
                status: 200, headers: {'Content-Type': 'application/json', 'ETag': 'W/\"synthetic-old\"'}
              })); });
            }
            return real(url, opts);
          };
          window.__oldAnswer = api('chats/H-1');
        }""")
        page.wait_for_function("() => typeof window.__releaseOld === 'function'")
        page.evaluate("() => api('chats/H-1')")
        page.evaluate("() => { answers.delete('chats/H-1'); window.__releaseOld(); }")
        page.evaluate("() => window.__oldAnswer")
        self.assertFalse(page.evaluate("() => answers.has('chats/H-1')"))

    def test_background_respects_server_retry_after(self):
        self.c.state()
        branch = self.below("H-1", "합성 대기 서버")
        self.c.say(branch, "합성 대기 말", cards=[])
        page = self.browser.new_page()
        self.addCleanup(page.close)
        attempts = []

        def route(request):
            if request.request.headers.get("x-background") == "1":
                import time
                attempts.append(time.monotonic())
                if len(attempts) == 1:
                    return request.fulfill(status=503, headers={"Retry-After": "1"}, json={"message": "합성 대기"})
            request.continue_()

        page.route(f"**/api/chats/{branch}", route)
        page.goto(self.url + "#chat/H-1")
        page.locator(".composer [type=submit]:not([disabled])").wait_for()
        page.wait_for_function("id => answers.has(`chats/${id}`)", arg=branch, timeout=15000)
        self.assertGreaterEqual(len(attempts), 2)
        self.assertGreaterEqual(attempts[1] - attempts[0], .9)

    def test_refused_branch_purges_every_cached_history_window(self):
        self.c.state()
        branch = self.below("H-1", "합성 거부")
        self.c.say(branch, "합성 접근 대상", cards=[])
        mid = self.c.show(branch)["messages"][-1]["id"]
        history = f"chats/{branch}?since={mid}"
        page = self.browser.new_page()
        self.addCleanup(page.close)
        page.goto(self.url + "#chat/H-1")
        page.locator(".composer [type=submit]:not([disabled])").wait_for()
        page.wait_for_function("id => answers.has(`chats/${id}`)", arg=branch)
        page.evaluate("path => api(path)", history)
        page.route(f"**/api/chats/{branch}*", lambda r: r.fulfill(status=404, json={"message": "합성 거부"}))
        self.c.say(branch, "거부 전에 생긴 합성 변경", cards=[])
        page.wait_for_function("id => deniedBranches.has(id)", arg=branch, timeout=15000)
        self.assertFalse(page.evaluate("id => [...answers.keys()].some(k => k === `chats/${id}` || k.startsWith(`chats/${id}?`))", branch))
        self.assertIsNone(page.evaluate("id => remembered({screen:'chat', id, key:`chat/${id}`})", branch))

    def test_refusal_removes_the_open_conversation(self):
        self.c.state()
        self.c.say("H-1", "더 이상 보이면 안 되는 합성 말", cards=[])
        page = self.browser.new_page()
        self.addCleanup(page.close)
        page.goto(self.url + "#chat/H-1")
        page.locator(".composer [type=submit]:not([disabled])").wait_for()
        page.route("**/api/chats/H-1", lambda r: r.fulfill(status=404, json={"message": "합성 거부"}))
        page.evaluate("() => refresh()")
        page.locator("#main", has_text="합성 거부").wait_for()
        self.assertNotIn("더 이상 보이면 안 되는 합성 말", page.locator("#main").inner_text())

    def test_offline_then_online_refreshes_offscreen_without_seen(self):
        self.c.state()
        branch = self.below("H-1", "합성 오프라인")
        self.c.say(branch, "합성 기존 말", cards=[])
        context = self.browser.new_context(viewport={"width": 390, "height": 844})
        self.addCleanup(context.close)
        page = context.new_page()
        seen = []
        page.on("request", lambda r: seen.append(r.url) if "/api/seen/" in r.url else None)
        page.goto(self.url + "#chat/H-1")
        page.locator(".composer [type=submit]:not([disabled])").wait_for()
        page.wait_for_function("id => answers.has(`chats/${id}`)", arg=branch)
        read_before = self.c.show(branch)["chat"]["read"]
        context.set_offline(True)
        self.c.say(branch, "연결 끊긴 동안의 합성 말", cards=[])
        page.evaluate("() => refresh()")
        page.wait_for_function("() => document.body.classList.contains('offline')")
        self.assertNotIn("연결 끊긴 동안", page.evaluate("id => answers.get(`chats/${id}`).text", branch))
        context.set_offline(False)
        page.wait_for_function("id => answers.get(`chats/${id}`)?.text.includes('연결 끊긴 동안의 합성 말')", arg=branch, timeout=15000)
        self.assertEqual(self.c.show(branch)["chat"]["read"], read_before)
        self.assertFalse(any(branch in url for url in seen))

    def test_false_navigator_offline_still_warms_and_real_offline_stops_without_tight_retry(self):
        self.c.state()
        one, two = self.below("H-1", "합성 거짓 오프라인"), self.below("H-1", "합성 실제 오프라인")
        context = self.browser.new_context(viewport={"width": 390, "height": 844})
        self.addCleanup(context.close)
        # Simulate loopback-only CI (--network none) where navigator.onLine is falsely false while HTTP succeeds.
        context.add_init_script("Object.defineProperty(Navigator.prototype, 'onLine', {get: () => false});")
        page = context.new_page()
        seen, bg_failed = [], []
        page.on("request", lambda r: seen.append(r.url) if "/api/seen/" in r.url else None)
        page.on("requestfailed", lambda r: bg_failed.append(r.url) if f"/api/chats/{two}" in r.url else None)
        page.goto(self.url + "#chat/H-1")
        page.locator(".composer [type=submit]:not([disabled])").wait_for()
        self.assertFalse(page.evaluate("() => navigator.onLine"))
        read_before = {b: self.c.show(b)["chat"]["read"] for b in (one, two)}
        self.c.say(one, "합성 요청", cards=[])
        msg = self.c.read(one)["waiting"][-1]["id"]
        self.c.reply("elm", one, [msg], "거짓 오프라인에서도 캐시됨", "answered")
        page.wait_for_function("id => answers.get(`chats/${id}`)?.text.includes('거짓 오프라인에서도 캐시됨')", arg=one, timeout=15000)
        page.wait_for_function("id => answers.has(`chats/${id}`)", arg=two, timeout=15000)
        # Now go genuinely offline with a queued background read: loop stops after at most one failed attempt (no tight retry).
        context.set_offline(True)
        self.c.say(two, "실제 끊김 뒤 새 말", cards=[])
        page.evaluate("id => { prefetchQueue.set(`chats/${id}`, { id, signal: 'offline-probe', priority: 0 }); void prefetchNext(); }", two)
        page.wait_for_function("() => !prefetching && !prefetchRunning", timeout=5000)
        page.wait_for_timeout(400)
        self.assertLessEqual(len(bg_failed), 1, bg_failed)
        # Recovering connectivity refreshes the offscreen branch without marking seen.
        context.set_offline(False)
        page.evaluate("() => refresh()")
        page.wait_for_function("id => answers.get(`chats/${id}`)?.text.includes('실제 끊김 뒤 새 말')", arg=two, timeout=15000)
        self.assertEqual(read_before, {b: self.c.show(b)["chat"]["read"] for b in (one, two)})
        self.assertFalse(any(b in url for b in (one, two) for url in seen))

    def test_permission_card_reserves_space_without_stale_content_or_actions(self):
        self.c.state()
        other = self.below("H-1", "합성 이동")
        task = self.take("합성 권한 작업")
        self.c.propose("elm", task, "합성 권한", ["허용", "거절"], "", "합성 이유", "permission", ["grant", "deny"])
        page = self.browser.new_page(viewport={"width": 390, "height": 844})
        self.addCleanup(page.close)
        pending, hold = [], [False]
        page.route("**/api/chats/H-1", lambda r: pending.append(r) if hold[0] else r.continue_())
        page.goto(self.url + "#chat/H-1")
        page.locator(".composer [type=submit]:not([disabled])").wait_for()
        card = page.locator(".messages .permission-card").first
        card.wait_for()
        height = card.bounding_box()["height"]
        page.evaluate("id => location.hash = '#chat/' + id", other)
        page.locator(".head h1", has_text="합성 이동").wait_for()
        page.locator(".composer [type=submit]:not([disabled])").wait_for()
        hold[0] = True
        page.evaluate("() => location.hash = '#chat/H-1'")
        page.locator(".scroll.early").wait_for()
        cached = page.locator(".scroll.early .permission-card").first
        self.assertEqual(cached.evaluate("e => getComputedStyle(e).visibility"), "hidden")
        self.assertEqual(cached.get_attribute("aria-hidden"), "true")
        self.assertAlmostEqual(cached.evaluate("e => e.getBoundingClientRect().height"), height, delta=1)
        self.assertEqual(cached.locator("button:not([disabled]), a[href]").count(), 0)
        hold[0] = False
        for request in pending:
            request.continue_()

    def test_hiding_an_actor_removes_offscreen_cached_answers(self):
        self.c.state()
        branch = self.below("H-1", "합성 숨김")
        self.c.say(branch, "합성 비공개 본문", cards=[])
        page = self.browser.new_page()
        self.addCleanup(page.close)
        page.goto(self.url + "#chat/H-1")
        page.locator(".composer [type=submit]:not([disabled])").wait_for()
        page.wait_for_function("id => answers.has(`chats/${id}`)", arg=branch)
        self.c.hide("elm", True)
        page.wait_for_function("() => state.hidden.includes('elm')", timeout=15000)
        self.assertFalse(page.evaluate("id => answers.has(`chats/${id}`)", branch))

    def warmed_beside_a_held_conversation(self):
        """H-1 open, with a branch of its assistant and another assistant's conversation warmed. From `hold` on, H-1 does not answer."""
        self.names = {"elm", "lark"}
        other = next(c["id"] for c in self.c.state()["chats"] if c["who"] == "lark")
        branch = self.below("H-1", "합성 보류")
        self.c.say(branch, "합성 비공개 본문", cards=[])
        self.c.say(other, "다른 비서의 합성 본문", cards=[])
        page = self.browser.new_page()
        self.addCleanup(page.close)
        hold, pending, background, posts = [False], [], [], []
        page.route("**/api/chats/H-1", lambda r: pending.append(r) if hold[0] else r.continue_())
        page.on("request", lambda r: background.append(r.url.rsplit("/", 1)[1]) if r.headers.get("x-background") == "1" else None)
        page.on("request", lambda r: posts.append(r.url.split("/api/", 1)[1]) if r.method == "POST" else None)
        page.goto(self.url + "#chat/H-1")
        page.locator(".composer [type=submit]:not([disabled])").wait_for()
        page.wait_for_function("ids => ids.every(id => answers.has(`chats/${id}`))", arg=[branch, other])
        page.wait_for_function("() => !prefetchRunning && !prefetchQueue.size && !asking")

        def release():
            hold[0] = False
            while pending:
                pending.pop().continue_()
        return page, branch, other, hold, release, background, posts

    def test_a_hidden_actor_is_purged_when_the_list_arrives_not_when_the_open_conversation_answers(self):
        page, branch, other, hold, release, background, posts = self.warmed_beside_a_held_conversation()
        hold[0] = True
        background.clear(), posts.clear()
        self.c.hide("elm", True)
        page.wait_for_function("() => state.hidden.includes('elm')", timeout=15000)
        self.assertEqual(page.evaluate("id => [answers.has(`chats/${id}`), answers.has('chats/H-1'), asking > 0]", branch), [False, False, True])
        self.assertEqual((background, posts), ([], []))
        release()
        page.wait_for_function("id => answers.has(`chats/${id}`)", arg=other, timeout=15000)  # the others are warmed again, as before
        page.wait_for_function("() => !prefetchRunning && !prefetchQueue.size && !asking")
        self.assertFalse(page.evaluate("id => answers.has(`chats/${id}`)", branch))
        self.assertNotIn(branch, background)
        self.c.hide("elm", False)
        page.wait_for_function("id => answers.has(`chats/${id}`)", arg=branch, timeout=15000)
        self.assertEqual(self.c.show(branch)["chat"]["read"], 0)

    def test_a_replaced_registration_is_purged_when_the_list_arrives(self):
        registrations = {"elm": "synthetic registration one", "lark": "synthetic registration lark"}
        self.c.registered = registrations.get
        page, branch, other, hold, release, background, posts = self.warmed_beside_a_held_conversation()
        before = page.evaluate("() => state.assistant_order.seen")
        hold[0] = True
        background.clear(), posts.clear()
        registrations["elm"] = "synthetic registration two"
        self.web.list_now.last = None  # the synthetic state cache has reached its normal expiry
        page.evaluate("() => { refresh(); }")
        page.wait_for_function("old => state.assistant_order.seen !== old", arg=before)
        self.assertEqual(page.evaluate("id => [answers.has(`chats/${id}`), asking > 0]", branch), [False, True])
        # A second state response must not bypass the still-pending identity confirmation.
        page.evaluate("() => { refresh(); }")
        page.wait_for_timeout(300)
        self.assertEqual((background, posts), ([], []))
        release()
        page.wait_for_function("id => answers.has(`chats/${id}`)", arg=branch, timeout=15000)
        page.wait_for_function("() => !prefetchRunning && !prefetchQueue.size && !asking")
        self.assertEqual(background.count(branch), 1)
        self.assertEqual(self.c.show(branch)["chat"]["read"], 0)

    def test_a_read_under_way_at_the_hiding_is_not_kept(self):
        page, branch, other, hold, release, background, posts = self.warmed_beside_a_held_conversation()
        late = []
        page.route(f"**/api/chats/{branch}", lambda r: late.append((r, r.fetch())))  # answered before the hiding, delivered after it
        self.c.say(branch, "합성 늦게 오는 본문", cards=[])
        for _ in range(150):
            if late:
                break
            page.wait_for_timeout(100)
        self.assertEqual(len(late), 1)
        hold[0] = True
        self.c.hide("elm", True)
        page.wait_for_function("() => state.hidden.includes('elm')", timeout=15000)
        self.assertFalse(page.evaluate("id => answers.has(`chats/${id}`)", branch))
        route, response = late[0]
        try:
            route.fulfill(response=response)
        except Exception:
            pass  # the page has given the request up
        release()
        page.wait_for_function("() => !prefetchRunning && !prefetchQueue.size && !asking")
        self.assertFalse(page.evaluate("id => answers.has(`chats/${id}`)", branch))

    def test_a_list_overtaken_by_a_newer_one_revokes_nothing(self):
        page, branch, other, hold, release, background, posts = self.warmed_beside_a_held_conversation()
        old = []

        def first_is_late(route):
            if old:
                route.continue_()
            else:
                old.append((route, route.fetch()))
        page.route("**/api/state", first_is_late)
        page.evaluate("() => { refresh(); }")
        for _ in range(50):
            if old:
                break
            page.wait_for_timeout(100)
        self.assertEqual(len(old), 1)
        self.c.hide("elm", True)
        page.evaluate("() => { refresh(); }")
        page.wait_for_function("id => state.hidden.includes('elm') && answers.has(`chats/${id}`)", arg=other, timeout=15000)
        page.wait_for_function("() => !prefetchRunning && !prefetchQueue.size")
        generation = page.evaluate("() => cacheGen")
        route, response = old[0]
        background.clear()
        route.fulfill(response=response)
        page.wait_for_function("() => !asking")
        self.assertEqual(page.evaluate("id => [cacheGen, answers.has(`chats/${id}`), state.hidden]", other), [generation, True, ["elm"]])
        self.assertEqual(background, [])

    def test_new_registration_invalidates_old_attachment_access(self):
        registrations = {"elm": "synthetic registration one"}
        self.c.registered = registrations.get
        self.c.state()
        branch = self.below("H-1", "합성 등록")
        held = self.c.reserve(branch, "합성 등록 파일.txt", 1)
        self.c.part_path(held["stored"]).write_bytes(b"x")
        file = self.c.stage(held)["id"]
        self.c.say(branch, "합성 등록 확인", files=[file], cards=[])
        page = self.browser.new_page()
        self.addCleanup(page.close)
        page.goto(self.url + "#chat/H-1")
        page.locator(".composer [type=submit]:not([disabled])").wait_for()
        page.wait_for_function("id => answers.has(`chats/${id}`)", arg=branch)
        before = page.evaluate("() => state.assistant_order.seen")
        registrations["elm"] = "synthetic registration two"
        self.web.list_now.last = None  # the synthetic state cache has reached its normal expiry
        page.evaluate("() => refresh()")
        page.wait_for_function("old => state.assistant_order.seen !== old", arg=before)
        page.wait_for_function("id => { const entry = answers.get(`chats/${id}`); return entry && JSON.parse(entry.text).messages.some(m => m.files?.some(f => f.again?.includes('elm'))); }", arg=branch, timeout=15000)
        self.assertEqual(self.c.show(branch)["chat"]["read"], 0)

    def test_deleted_attachment_is_not_disclosed_from_cached_preview(self):
        self.c.registered = lambda who: f"synthetic registration {who}"
        self.c.state()
        other = self.below("H-1", "합성 첨부 이동")
        reserved = self.c.reserve("H-1", "합성-첨부.txt", 1)
        self.c.part_path(reserved["stored"]).write_bytes(b"x")
        file = self.c.stage(reserved)["id"]
        self.c.say("H-1", "합성 첨부 말", files=[file], cards=[])
        page = self.browser.new_page(viewport={"width": 390, "height": 844})
        self.addCleanup(page.close)
        pending, hold, fetched = [], [False], []
        page.on("request", lambda r: fetched.append(r.url) if "/files/" in r.url else None)
        page.route("**/api/chats/H-1", lambda r: pending.append(r) if hold[0] else r.continue_())
        page.goto(self.url + "#chat/H-1")
        page.locator(".composer [type=submit]:not([disabled])").wait_for()
        card = page.locator(".files .file-card").first
        height = card.bounding_box()["height"]
        page.evaluate("id => location.hash = '#chat/' + id", other)
        page.locator(".head h1", has_text="합성 첨부 이동").wait_for()
        page.locator(".composer [type=submit]:not([disabled])").wait_for()
        hold[0] = True
        self.c.delete(file)
        fetched.clear()
        page.evaluate("() => location.hash = '#chat/H-1'")
        page.locator(".scroll.early").wait_for()
        cached = page.locator(".scroll.early .file-card").first
        self.assertEqual(cached.evaluate("e => getComputedStyle(e).visibility"), "hidden")
        self.assertEqual(cached.get_attribute("aria-hidden"), "true")
        self.assertAlmostEqual(cached.evaluate("e => e.getBoundingClientRect().height"), height, delta=1)
        self.assertEqual(fetched, [])
        hold[0] = False
        for request in pending:
            request.continue_()

    def test_webkit_permission_file_offline_and_hidden_actor(self):
        webkit = self.play.webkit.launch()
        self.addCleanup(webkit.close)
        original = self.browser
        self.browser = webkit
        try:
            self.test_permission_card_reserves_space_without_stale_content_or_actions()
            self.test_deleted_attachment_is_not_disclosed_from_cached_preview()
            self.test_offline_then_online_refreshes_offscreen_without_seen()
            self.test_new_registration_invalidates_old_attachment_access()
            self.test_hiding_an_actor_removes_offscreen_cached_answers()
        finally:
            self.browser = original

    def test_unrelated_cache_signal_does_not_redraw_the_open_screen(self):
        self.c.state()
        branch = self.below("H-1", "합성 무관 갈래")
        self.c.say("H-1", "합성 열린 말", cards=[])
        self.c.say(branch, "합성 다른 말", cards=[])
        for width in (390, 1280):
            with self.subTest(width=width):
                page = self.browser.new_page(viewport={"width": width, "height": 844})
                self.addCleanup(page.close)
                page.goto(self.url + "#chat/H-1")
                page.locator(".composer [type=submit]:not([disabled])").wait_for()
                page.wait_for_function("() => !prefetching && !prefetchQueue.size")
                page.evaluate("""id => {
                  window.__bubble = document.querySelector('#main .bubble');
                  window.__row = document.querySelector('#chats a');
                  state.chats.find(c => c.id === id).cache_revision = 'synthetic-old';
                  draw();
                  window.__bubble = document.querySelector('#main .bubble');
                  window.__row = document.querySelector('#chats a');
                }""", branch)
                page.evaluate("() => refresh()")
                self.assertNotEqual(page.evaluate("id => chat(id).cache_revision", branch), "synthetic-old")
                self.assertTrue(page.evaluate("() => window.__bubble.isConnected"), "conversation redrawn")
                self.assertTrue(page.evaluate("() => !window.__row || window.__row.isConnected"), "sidebar redrawn")
                page.evaluate("id => { chat(id).cache_revision = 'synthetic-other'; syncSidebarChats('H-1'); }", branch)
                self.assertTrue(page.evaluate("() => !window.__row || window.__row.isConnected"), "read sync redrew sidebar")

    def test_just_read_preview_has_the_live_geometry_without_early_seen(self):
        self.c.state()
        branch = self.below("H-1", "합성 방금 읽음")
        for n in range(12):
            self.c.say(branch, f"합성 앞선 말 {n}", cards=[])
        self.c.seen(branch, 10**9)
        mine = self.c.read(branch)["waiting"][-1]["id"]
        for engine in ("chromium", "webkit"):
            for refused in (False, True):
                with self.subTest(engine=engine, refused=refused):
                    browser = getattr(self.play, engine).launch()
                    try:
                        page = browser.new_page(viewport={"width": 390, "height": 844})
                        page.set_default_timeout(15000)
                        held, hold, seen = [], [False], []

                        def chats(route):
                            held.append(route) if hold[0] else route.continue_()

                        def acknowledge(route):
                            seen.append(route.request.url)
                            route.fulfill(status=500, json={"message": "합성 실패"}) if refused else route.continue_()

                        page.route(f"**/api/chats/{branch}", chats)
                        page.route(f"**/api/seen/{branch}", acknowledge)
                        page.goto(self.url + "#chat/H-1")
                        page.locator(".composer [type=submit]:not([disabled])").wait_for()
                        self.c.reply("elm", branch, [mine], f"합성 새 답변 {engine} {refused}", "answered")
                        page.wait_for_function("a => answers.get(`chats/${a[0]}`)?.text.includes(a[1])", arg=[branch, f"합성 새 답변 {engine} {refused}"])
                        self.assertEqual(seen, [])  # warming never reads
                        hold[0] = True
                        page.evaluate("id => location.hash = '#chat/' + id", branch)
                        page.locator(".scroll.early .new-line").wait_for()  # not yet read: the divider belongs there
                        self.assertEqual(seen, [])
                        hold[0] = False
                        with page.expect_response(f"**/api/seen/{branch}"):
                            while held:
                                held.pop(0).continue_()
                        page.locator(".scroll:not(.early) .new-line").wait_for()
                        hold[0] = True
                        page.evaluate("() => location.hash = '#chat/H-1'")
                        page.locator(".head h1", has_text="합성 방금 읽음").wait_for(state="detached")
                        page.evaluate("id => location.hash = '#chat/' + id", branch)
                        page.locator(".scroll.early").wait_for()
                        top = "() => document.querySelector('#main .scroll li:last-child .bubble').getBoundingClientRect().top"
                        self.assertEqual(page.locator(".scroll.early .new-line").count(), 1 if refused else 0)
                        before = page.evaluate(top)
                        hold[0] = False
                        while held:
                            held.pop(0).continue_()
                        page.locator(".scroll:not(.early) .bubble").first.wait_for()
                        self.assertEqual(page.locator(".new-line").count(), 1 if refused else 0)
                        self.assertAlmostEqual(page.evaluate(top), before, delta=1)
                    finally:
                        hold[0] = False
                        browser.close()
                        self.c.seen(branch, 10**9)
                        mine = self.say_again(branch)

    def say_again(self, branch):
        self.c.say(branch, "합성 다음 요청", cards=[])
        self.c.seen(branch, 10**9)
        return self.c.read(branch)["waiting"][-1]["id"]

    def throttled_page(self):
        """Background reads answer as the test says; every one is counted with how many were under way."""
        self.c.state()
        for n in range(6):
            self.c.say(self.below("H-1", f"합성 절제 {n}"), "합성 말", cards=[])
        page = self.browser.new_page()
        self.addCleanup(page.close)
        page.add_init_script("""(() => {
          const real = fetch.bind(window);
          window.__bg = { calls: 0, now: 0, most: 0, mode: '503', release: null };
          window.fetch = async (url, opts) => {
            if (opts?.headers?.['X-Background'] !== '1') return real(url, opts);
            const bg = window.__bg;
            bg.calls += 1; bg.now += 1; bg.most = Math.max(bg.most, bg.now);
            try {
              if (bg.mode === 'hold') await new Promise(go => { bg.release = () => { bg.mode = 'slow'; go(); }; });
              else await new Promise(go => setTimeout(go, 20));
              if (bg.mode === '503') return new Response('{}', { status: 503, headers: { 'Retry-After': '30' } });
              return await real(url, opts);
            } finally { bg.now -= 1; }
          };
        })()""")
        return page

    # A message task is not clamped as a nested timer is, so it lands inside the loop's own zero-length rest.
    HAMMER = """async ms => {
      const channel = new MessageChannel(), turn = () => new Promise(go => { channel.port1.onmessage = go; channel.port2.postMessage(0); });
      const until = Date.now() + ms;
      while (Date.now() < until) { void prefetchNext(); await turn(); }
    }"""

    def test_background_loop_is_single_through_its_idle_sleep(self):
        page = self.throttled_page()
        page.add_init_script("window.__bg.mode = 'hold'")
        page.goto(self.url + "#chat/H-1")
        page.wait_for_function("() => window.__bg.release")
        page.evaluate("() => window.__bg.release()")
        page.evaluate(self.HAMMER, 1500)
        self.assertEqual(page.evaluate("() => window.__bg.most"), 1)

    def test_throttle_learned_elsewhere_stops_the_running_loop(self):
        page = self.throttled_page()
        page.add_init_script("window.__bg.mode = 'hold'")
        page.goto(self.url + "#chat/H-1")
        page.wait_for_function("() => window.__bg.release")
        page.evaluate("() => { busyUntil = Date.now() + 30000; window.__bg.release(); }")
        page.wait_for_function("() => !window.__bg.now")
        page.wait_for_timeout(1000)
        self.assertEqual(page.evaluate("() => window.__bg.calls"), 1)

    def open_page(self, script=None, **options):
        page = self.browser.new_page(**options)
        self.addCleanup(page.close)
        page.set_default_timeout(15000)
        if script:
            page.add_init_script(script)
        page.goto(self.url + "#chat/H-1")
        page.locator(".composer [type=submit]:not([disabled])").wait_for()
        return page

    IDLE = "() => !asking && !prefetching && !prefetchQueue.size"

    def watch_reads(self, page):
        """(path, warmed or not) of every conversation read; observed only, so the browser's own cache is as it is in use."""
        reads = []
        page.on("request", lambda r: reads.append((r.url.split("/api/")[1], r.headers.get("x-background") == "1")) if "/api/chats/" in r.url else None)
        return reads

    def test_an_opened_conversation_stays_after_it_is_put_away_but_is_not_warmed(self):
        self.c.state()
        opened, unopened = self.below("H-1", "합성 열어 본"), self.below("H-1", "합성 안 열어 본")
        for branch in (opened, unopened):
            self.c.say(branch, "합성 말", cards=[])
        page = self.open_page()
        page.wait_for_function("ids => ids.every(id => answers.has(`chats/${id}`))", arg=[opened, unopened])
        page.evaluate("id => location.hash = '#chat/' + id", opened)
        page.locator(".scroll:not(.early) .bubble", has_text="합성 말").wait_for()
        page.evaluate("() => location.hash = '#chat/H-1'")
        page.wait_for_function(self.IDLE)
        reads = self.watch_reads(page)
        for branch in (opened, unopened):
            self.s._run(lambda db, now, ident=int(branch[2:]): db.execute("UPDATE chats SET archived_at=? WHERE id=?", (now, ident)))
        page.evaluate("() => refresh()")
        page.wait_for_function("id => chat(id).archived", arg=opened)
        page.wait_for_function(self.IDLE)
        held = "id => answers.has(`chats/${id}`)"
        self.assertEqual((page.evaluate(held, opened), page.evaluate(held, unopened)), (True, False))
        self.assertEqual([path for path, _ in reads if path in (f"chats/{opened}", f"chats/{unopened}")], [])
        # The assistant gone: what was opened after that stays as well, through later lists.
        self.names = set()
        page.evaluate("() => refresh()")
        page.wait_for_function("() => !state.assistants.length")
        page.evaluate("id => location.hash = '#chat/' + id", opened)
        page.locator(".scroll:not(.early) .bubble", has_text="합성 말").wait_for()
        page.evaluate("() => location.hash = '#chats'")
        page.evaluate("() => refresh()")
        page.wait_for_function(self.IDLE)
        self.assertTrue(page.evaluate(held, opened))
        # Hidden or gone from the list drops it.
        for change in ("state.hidden = [chat(id).who]", "state.chats = state.chats.filter(c => c.id !== id)"):
            with self.subTest(change=change):
                self.assertFalse(page.evaluate(f"""id => {{
                  const kept = answers.get(`chats/${{id}}`), next = {{ ...state, chats: [...state.chats], [READ_AT]: state[READ_AT] }}, was = state;
                  state = next; {change}; scheduleBranches(state); state = was;
                  const has = answers.has(`chats/${{id}}`); answers.set(`chats/${{id}}`, kept); return has;
                }}""", opened))

    def test_a_hidden_name_is_matched_whole_and_not_inside_words(self):
        self.c.state()
        self.c.say("H-1", "합성 elmwood 본문", cards=[])
        page = self.open_page()
        kept = "names => { state.hidden = names; return Boolean(remembered({screen:'chat', id:'H-1', key:'chat/H-1'})); }"
        self.assertTrue(page.evaluate(kept, ["el", "합성", "wood"]))
        self.assertFalse(page.evaluate(kept, ["elm"]))
        self.assertTrue(page.evaluate("() => mentions({ deep: [{ elm: 1 }] }, new Set(['elm']))"))

    def test_the_budget_keeps_what_matters_before_what_is_only_warmed(self):
        self.c.state()
        ids = [self.below("H-1", f"합성 예산 {n}") for n in range(4)]
        page = self.open_page(viewport={"width": 390, "height": 844})
        page.wait_for_function(self.IDLE)
        out = page.evaluate("""([waiting, seen, cold, colder]) => {
          answers.clear(); visits.clear();
          const size = n => ({ tag: 't', text: 'a'.repeat(n), had: '' }), held = () => [...answers.keys()].map(p => p.slice(6));
          chat(waiting).unread = 1; for (const id of [seen, cold, colder]) chat(id).unread = chat(id).turns = chat(id).active = 0;
          noteVisit(seen);
          keepAnswer(`chats/${seen}`, size(600000)); keepAnswer(`chats/${cold}`, size(600000));
          keepAnswer(`chats/H-1`, size(600000));
          const before = crowded; keepAnswer(`chats/${colder}`, size(600000));
          const afterCold = held(), refused = crowded - before;
          keepAnswer(`chats/${waiting}`, size(600000));
          const afterWaiting = held();
          keepAnswer(`chats/${seen}`, size(1300000));
          return { afterCold, refused, afterWaiting, last: held() };
        }""", ids)
        waiting, seen, cold, colder = ids
        self.assertEqual((sorted(out["afterCold"]), out["refused"]), (sorted([seen, cold, "H-1"]), 1))
        self.assertEqual(sorted(out["afterWaiting"]), sorted([seen, "H-1", waiting]))
        self.assertEqual(sorted(out["last"]), sorted(["H-1", waiting]))  # the opened one yields to the open and the waiting

    def test_warming_covers_large_branches_with_bounded_previews(self):
        self.c.state()
        branches = [self.below("H-1", f"합성 큰 {n}") for n in range(10)]
        for branch in branches:
            self.s._run(lambda db, now, ident=int(branch[2:]): db.executemany(
                "INSERT INTO messages(chat,sender,text,at) VALUES(?,?,?,?)", [(ident, "elm", "가" * 2000, now)] * 250))
            self.c.seen(branch, 10**9)
        page = self.browser.new_page(viewport={"width": 390, "height": 844})
        self.addCleanup(page.close)
        reads = self.watch_reads(page)
        page.goto(self.url + "#chat/H-1")
        page.locator(".composer [type=submit]:not([disabled])").wait_for()
        page.wait_for_function("() => prefetchSignals.size && !asking && !prefetching && !prefetchQueue.size", timeout=30000)
        held = page.evaluate("() => [...answers.keys()].filter(p => p.startsWith('chats/')).length")
        warmed = [path for path, background in reads if background]
        self.assertEqual(len(warmed), len(branches), (held, warmed))
        self.assertEqual(held, len(branches) + 1)
        self.assertTrue(page.evaluate("ids => ids.every(id => answers.get(`chats/${id}`)?.compact)", branches))
        self.assertLessEqual(page.evaluate("() => [...answers.values()].reduce((n, a) => n + 2 * a.text.length, 0)"), 4_000_000)

    def test_a_list_newer_than_the_open_conversation_is_read_again_after_leaving(self):
        self.c.state()
        branch = self.below("H-1", "합성 어긋남")
        self.c.say(branch, "읽힐 합성 말", cards=[])
        page = self.open_page("""(() => {
          const real = fetch.bind(window); window.__holdList = false;
          window.fetch = (url, opts) => {
            if (String(url).startsWith('/api/wait')) return new Promise(() => {});  // only the test asks again
            if (url === '/api/state' && window.__holdList) return new Promise(go => { window.__list = () => go(real(url, opts)); });
            return real(url, opts);
          };
        })()""")
        page.evaluate("id => location.hash = '#chat/' + id", branch)
        page.locator(".scroll:not(.early) .bubble", has_text="읽힐 합성 말").wait_for()
        page.wait_for_function(self.IDLE)
        with page.expect_response(f"**/api/chats/{branch}") as answered:
            page.evaluate("() => { window.__holdList = true; void refresh(); }")
        answered.value.finished()
        page.wait_for_function("() => window.__list")
        page.wait_for_timeout(100)
        self.c.read(branch, me="elm")  # after the conversation was read, before the list is
        page.evaluate("() => { window.__holdList = false; window.__list(); }")
        page.wait_for_function("() => !asking")
        read = "id => JSON.parse(answers.get(`chats/${id}`).text).messages.some(m => m.text === '읽힐 합성 말' && m.read)"
        self.assertFalse(page.evaluate(read, branch))
        page.evaluate("() => location.hash = '#chat/H-1'")
        page.wait_for_function(read, arg=branch)

    def test_only_the_last_history_window_is_read_again(self):
        self.c.state()
        branch = self.below("H-1", "합성 창")
        self.s._run(lambda db, now: db.executemany("INSERT INTO messages(chat,sender,text,at) VALUES(?,?,?,?)",
                                                   [(int(branch[2:]), "elm", f"합성 {i}", now) for i in range(330)]))
        first = self.c.show(branch)["messages"][0]["id"]
        windows = [f"chats/{branch}?since={first - n}" for n in (5, 10, 15)]
        page = self.open_page()
        for window in windows:
            page.evaluate("path => api(path)", window)
        page.wait_for_function(self.IDLE)
        reads = self.watch_reads(page)
        self.c.say(branch, "합성 창 새 말", cards=[])
        page.wait_for_function("p => answers.get(p)?.text.includes('합성 창 새 말')", arg=windows[-1])
        page.wait_for_function(self.IDLE)
        self.assertEqual(sorted(path for path, warmed in reads if warmed and branch in path), sorted([f"chats/{branch}", windows[-1]]))
        self.assertEqual(page.evaluate("id => [...answers.keys()].filter(p => p.startsWith(`chats/${id}?`))", branch), [windows[-1]])

    def test_a_covered_conversation_is_warmed_and_never_seen(self):
        self.c.state()
        branch = self.below("H-1", "합성 덮인")
        self.c.say(branch, "합성 요청", cards=[])
        mine = self.c.read(branch)["waiting"][-1]["id"]
        page = self.open_page()
        page.evaluate("id => location.hash = '#chat/' + id", branch)
        page.locator(".scroll:not(.early) .bubble", has_text="합성 요청").wait_for()
        page.wait_for_function(self.IDLE)
        reads = self.watch_reads(page)
        seen = []
        page.on("request", lambda r: seen.append(r.url) if "/api/seen/" in r.url else None)
        page.evaluate("() => { isChatMasked = () => true; }")
        self.c.reply("elm", branch, [mine], "덮인 동안의 합성 답", "answered")
        page.wait_for_function("id => answers.get(`chats/${id}`).text.includes('덮인 동안의 합성 답')", arg=branch)
        page.wait_for_function(self.IDLE)
        self.assertIn((f"chats/{branch}", True), reads)
        self.assertEqual(seen, [])
        self.assertGreater(page.evaluate("id => chat(id).unread", branch), 0)

    def test_a_real_retry_after_is_waited_out(self):
        self.c.state()
        branches = [self.below("H-1", f"합성 서버 대기 {n}") for n in range(5)]
        app, warmed = self.web.app, []

        async def crowded(scope, receive, send):
            if scope["type"] == "http" and (b"x-background", b"1") in scope["headers"]:
                warmed.append(time.monotonic())
                if len(warmed) <= 2:
                    await send({"type": "http.response.start", "status": 503, "headers": [(b"retry-after", b"2"), (b"content-type", b"application/json")]})
                    await send({"type": "http.response.body", "body": b"{}"})
                    return
            await app(scope, receive, send)

        self.web.app = crowded
        page = self.open_page()
        page.wait_for_function("ids => ids.every(id => answers.has(`chats/${id}`))", arg=branches, timeout=20000)
        self.assertEqual(len(warmed), 2 + len(branches))
        for refused in (0, 1):
            self.assertGreaterEqual(warmed[refused + 1] - warmed[refused], 1.9)
