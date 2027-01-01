"""Synthetic link-route canonical cache regression."""
import test_ui

class LinkCache(test_ui.Page):
    def test_link_route_updates_canonical_cache_before_list_reopen(self):
        self.c.state()
        self.c.say('H-1', 'Synthetic anchor', cards=[])
        anchor = self.c.read('H-1')['waiting'][-1]['id']
        for engine in ('chromium','webkit'):
            browser=getattr(self.play,engine).launch(); ctx=browser.new_context(viewport={'width':390,'height':844}); page=ctx.new_page(); held=[]
            try:
                page.goto(self.url+'#chat/H-1')
                page.locator('.composer [type=submit]:not([disabled])').wait_for()
                page.evaluate('id => { location.hash = `#chat/H-1/${id}`; }',anchor)
                page.wait_for_function('() => !asking && !prefetchRunning && !prefetchQueue.size')
                for n in range(3):
                    self.c.say('H-1',f'Synthetic prompt {engine} {n}',cards=[])
                    msg = self.c.read('H-1')['waiting'][-1]['id']
                    self.c.reply('elm','H-1',[msg],f'Synthetic new {engine} {n}','answered')
                    page.evaluate('() => { refresh(); }')
                    page.wait_for_function('() => !asking && !prefetchRunning && !prefetchQueue.size')
                page.locator('.composer textarea').fill(f'Synthetic reply {engine}')
                page.locator('.composer [type=submit]').click()
                page.wait_for_function('text => answers.get("chats/H-1")?.text.includes(text) && !asking && !prefetchRunning && !prefetchQueue.size',arg=f'Synthetic reply {engine}',timeout=15000)
                page.evaluate("() => { location.hash = '#chats'; }")
                page.wait_for_function('() => !asking')
                page.route('**/api/chats/H-1',lambda r:held.append(r))
                page.evaluate("() => { location.hash = '#chat/H-1'; }")
                page.locator('.scroll.early').wait_for()
                for text in [f'Synthetic new {engine} {n}' for n in range(3)]+[f'Synthetic reply {engine}']:
                    self.assertIn(text,page.locator('.scroll.early').inner_text())
            finally:
                for r in held: r.continue_()
                ctx.close();browser.close()

    def test_quote_click_refreshes_canonical_cache_before_list_reopen(self):
        self.c.state()
        self.c.say('H-1', 'Synthetic question for quote', cards=[])
        question = self.c.read('H-1')['waiting'][-1]['id']
        self.c.reply('elm', 'H-1', [question], 'Synthetic quoted answer', 'answered')
        anchor = self.c.show('H-1')['messages'][-1]['id']
        self.c.say('H-1', 'Synthetic quoting reply', reply_to=anchor, cards=[])
        for engine in ('chromium', 'webkit'):
            browser = getattr(self.play, engine).launch()
            ctx = browser.new_context(viewport={'width': 390, 'height': 844})
            page = ctx.new_page(); held = []
            try:
                page.goto(self.url + '#chat/H-1')
                page.locator('.composer [type=submit]:not([disabled])').wait_for()
                quote = page.locator('.message', has_text='Synthetic quoting reply').locator('a.quote')
                quote.click()
                page.wait_for_function('id => route().screen === "chat" && route().message === String(id) && !asking', arg=anchor)
                for n in range(3):
                    self.c.say('H-1', f'Synthetic quote prompt {engine} {n}', cards=[])
                    msg = self.c.read('H-1')['waiting'][-1]['id']
                    self.c.reply('elm', 'H-1', [msg], f'Synthetic quote answer {engine} {n}', 'answered')
                    page.evaluate('() => { refresh(); }')
                    page.wait_for_function('() => !asking && !prefetchRunning && !prefetchQueue.size')
                page.wait_for_function('text => answers.get("chats/H-1")?.text.includes(text)', arg=f'Synthetic quote answer {engine} 2')
                page.evaluate("() => { location.hash = '#chats'; }")
                page.wait_for_function('() => !asking')
                page.route('**/api/chats/H-1', lambda r: held.append(r))
                page.locator('main .chat-row[href="#chat/H-1"]').click()
                early = page.locator('.scroll.early'); early.wait_for()
                page.wait_for_timeout(100)
                self.assertTrue(held, 'canonical revalidation must be delayed during preview')
                for n in range(3):
                    self.assertIn(f'Synthetic quote answer {engine} {n}', early.inner_text())
            finally:
                for r in held: r.continue_()
                ctx.close(); browser.close()
