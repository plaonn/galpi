"""Synthetic regressions for bounded warming and foreground scheduling."""
import test_ui


class Coverage(test_ui.Page):
    def test_compact_preview_preserves_recent_message_and_does_not_become_delta_base(self):
        self.c.registered = lambda who: 'synthetic registration ' + who
        self.c.state()
        branch = self.below('H-1', 'Synthetic preview')
        self.s._run(lambda db, now: db.executemany(
            'INSERT INTO messages(chat,sender,text,at) VALUES(?,?,?,?)',
            [(int(branch[2:]), 'elm', 'older ' + 'x' * 2000, now)] * 100))
        reserved = self.c.reserve(branch, 'synthetic-file.txt', 1)
        self.c.part_path(reserved['stored']).write_bytes(b'x')
        file = self.c.stage(reserved)['id']
        self.c.say(branch, 'Newest **bold** [link](https://example.invalid/)', files=[file], cards=[])
        for engine in ('chromium', 'webkit'):
            browser = getattr(self.play, engine).launch()
            for width in (390, 1280):
                before = self.c.show(branch)['chat']['read']
                ctx = browser.new_context(viewport={'width': width, 'height': 844})
                page = ctx.new_page(); held = []; requests = []
                try:
                    page.goto(self.url + '#chat/H-1')
                    page.wait_for_function('id => answers.get(`chats/${id}`)?.compact && !prefetchRunning', arg=branch)
                    self.assertEqual(before, self.c.show(branch)['chat']['read'])
                    def hold(route):
                        requests.append(route.request.headers)
                        held.append(route)
                    page.route('**/api/chats/' + branch, hold)
                    page.evaluate("id => location.hash = '#chat/' + id", branch)
                    page.locator('.scroll.early .bubble', has_text='Newest bold link').wait_for()
                    self.assertEqual(page.locator('.scroll.early .bubble strong').last.inner_text(), 'bold')
                    self.assertEqual(page.locator('.scroll.early .bubble a[href]').count(), 0)
                    self.assertEqual(page.locator('.head h1').inner_text(), 'Synthetic preview')
                    self.assertEqual(page.locator('.scroll.early .file-card').first.get_attribute('aria-hidden'), 'true')
                    self.assertIn('최근 대화 일부', page.locator('.early-status').inner_text())
                    page.wait_for_function('() => asking > 0')
                    self.assertEqual(before, self.c.show(branch)['chat']['read'])
                    self.assertTrue(held)
                    self.assertNotIn('if-none-match', requests[0])
                    held.pop().continue_()
                    page.locator('.scroll:not(.early) .bubble', has_text='Newest bold link').wait_for()
                    self.assertFalse(page.evaluate('id => answers.get(`chats/${id}`)?.compact', branch))
                finally:
                    for route in held:
                        route.continue_()
                    ctx.close()
            browser.close()

    def test_state_schedules_while_active_detail_is_delayed(self):
        self.c.state()
        branch = self.below('H-1', 'Synthetic independent state')
        page = self.browser.new_page(); pending = []
        self.addCleanup(page.close)
        page.route('**/api/chats/H-1', lambda route: pending.append(route))
        page.goto(self.url + '#chat/H-1')
        try:
            page.wait_for_function('id => answers.has(`chats/${id}`)', arg=branch, timeout=10000)
            self.assertTrue(pending)
            self.assertGreater(page.evaluate('asking'), 0)
        finally:
            for route in pending:
                route.continue_()

    def test_oversized_message_does_not_stop_later_branches(self):
        self.c.state()
        huge = self.below('H-1', 'Synthetic oversized')
        small = self.below('H-1', 'Synthetic small')
        self.s._run(lambda db, now: db.execute(
            'INSERT INTO messages(chat,sender,text,at) VALUES(?,?,?,?)',
            (int(huge[2:]), 'elm', 'x' * 2100000, now)))
        self.c.seen(huge, 10**9)
        self.c.say(small, 'small synthetic text', cards=[])
        page = self.browser.new_page(viewport={'width': 390, 'height': 844})
        self.addCleanup(page.close)
        page.goto(self.url + '#chat/H-1')
        page.wait_for_function('id => answers.has(`chats/${id}`) && !prefetchRunning && !prefetchQueue.size', arg=small, timeout=30000)
        self.assertFalse(page.evaluate('id => answers.has(`chats/${id}`)', huge))
        self.assertLessEqual(page.evaluate('() => [...answers.values()].reduce((n,a) => n + 2*a.text.length, 0)'), 4000000)

    def test_fresh_message_while_hidden_waits_for_visible_without_seen(self):
        self.c.state()
        branch = self.below('H-1', 'Synthetic hidden event')
        for engine in ('chromium', 'webkit'):
            browser = getattr(self.play, engine).launch()
            for width in (390, 1280):
                context = browser.new_context(viewport={'width': width, 'height': 844})
                page = context.new_page()
                try:
                    page.goto(self.url + '#chat/H-1')
                    page.wait_for_function('id => answers.has(`chats/${id}`) && !prefetchRunning', arg=branch)
                    read = self.c.show(branch)['chat']['read']
                    page.evaluate("() => { Object.defineProperty(document, 'visibilityState', {configurable: true, get: () => 'hidden'}); document.dispatchEvent(new Event('visibilitychange')); }")
                    text = f'Synthetic hidden {engine} {width}'
                    self.c.say(branch, text, cards=[])
                    page.wait_for_timeout(600)
                    self.assertFalse(page.evaluate('(x) => answers.get(`chats/${x.id}`)?.text.includes(x.text)', {'id': branch, 'text': text}))
                    page.evaluate("() => { Object.defineProperty(document, 'visibilityState', {configurable: true, get: () => 'visible'}); document.dispatchEvent(new Event('visibilitychange')); }")
                    page.wait_for_function('(x) => answers.get(`chats/${x.id}`)?.text.includes(x.text)', arg={'id': branch, 'text': text}, timeout=15000)
                    self.assertEqual(self.c.show(branch)['chat']['read'], read)
                finally:
                    context.close()
            browser.close()
