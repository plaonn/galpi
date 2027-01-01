"""Synthetic reproductions of PR76 review regressions."""
import test_ui

class Review(test_ui.Page):
    def test_foreground_message_link_does_not_warm_same_conversation_on_unrelated_writes(self):
        self.c.state()
        other = self.below('H-1', 'Other synthetic')
        self.c.say('H-1', 'Link target', cards=[])
        msg = self.c.read('H-1')['waiting'][-1]['id']
        for engine in ('chromium', 'webkit'):
            browser = getattr(self.play, engine).launch()
            context = browser.new_context(viewport={'width':390,'height':844})
            page = context.new_page(); backgrounds=[]
            page.on('request', lambda r: backgrounds.append(r.url) if r.headers.get('x-background') == '1' and '/api/chats/H-1' in r.url else None)
            try:
                page.goto(self.url + f'#chat/H-1/{msg}')
                page.locator('.composer [type=submit]:not([disabled])').wait_for()
                page.wait_for_function('() => !asking && !prefetchRunning && !prefetchQueue.size')
                backgrounds.clear()
                for n in range(8):
                    self.c.say(other, f'Unrelated {engine} {n}', cards=[])
                    page.evaluate('() => { refresh(); }')
                    page.wait_for_function('() => !asking && !prefetchRunning && !prefetchQueue.size')
                self.assertEqual(backgrounds, [])
            finally:
                context.close(); browser.close()

    def test_visited_full_cache_survives_offscreen_refresh(self):
        self.c.state()
        branch = self.below('H-1', 'Visited synthetic')
        self.s._run(lambda db, now: db.executemany('INSERT INTO messages(chat,sender,text,at) VALUES(?,?,?,?)', [(int(branch[2:]),'elm',f'Full {n} '+ 'x'*1200,now) for n in range(93)]))
        for engine in ('chromium','webkit'):
            browser = getattr(self.play,engine).launch(); context=browser.new_context(viewport={'width':390,'height':844}); page=context.new_page()
            try:
                page.goto(self.url + '#chat/' + branch)
                page.locator('.composer [type=submit]:not([disabled])').wait_for()
                page.locator('.scroll').evaluate('(e) => { e.scrollTop = 1000; e.dispatchEvent(new Event(\"scroll\")); }')
                page.wait_for_timeout(150)
                page.evaluate("() => { location.hash = '#chat/H-1'; }")
                page.wait_for_function('() => !asking && !prefetchRunning && !prefetchQueue.size')
                self.c.say(branch, f'Fresh {engine}', cards=[])
                page.evaluate('() => { refresh(); }')
                page.wait_for_function('(x) => answers.get(`chats/${x.id}`)?.text.includes(x.text) && !prefetchRunning', arg={'id':branch,'text':f'Fresh {engine}'})
                out=page.evaluate('id => {const a=answers.get(`chats/${id}`);return [a.compact,JSON.parse(a.text).messages.length]}', branch)
                self.assertEqual(out[0], False); self.assertGreaterEqual(out[1], 93)
                pending=[]
                page.route('**/api/chats/' + branch, lambda r: pending.append(r))
                page.evaluate("id => { location.hash = '#chat/' + id; }", branch)
                early=page.locator('.scroll.early'); early.wait_for()
                self.assertAlmostEqual(early.evaluate('(e) => e.scrollTop'), 1000, delta=100)
                for route in pending: route.continue_()
            finally:
                context.close(); browser.close()

    def test_foreground_detail_gets_bounded_grace_before_background(self):
        self.c.state(); branch=self.below('H-1','Grace synthetic')
        for engine in ('chromium','webkit'):
            browser=getattr(self.play,engine).launch(); ctx=browser.new_context(); page=ctx.new_page(); pending=[]; bg=[]
            try:
                page.route('**/api/chats/H-1', lambda r: pending.append(r))
                page.on('request', lambda r: bg.append(r.url) if r.headers.get('x-background')=='1' else None)
                page.goto(self.url+'#chat/H-1')
                page.wait_for_function('() => state !== null && prefetchQueue.size > 0')
                page.wait_for_timeout(400)
                self.assertEqual(bg, [])
                self.assertTrue(pending); pending.pop().continue_()
                page.wait_for_function('id => answers.has(`chats/${id}`)',arg=branch,timeout=5000)
            finally:
                for route in pending: route.continue_()
                ctx.close();browser.close()

    def test_visited_large_task_history_is_not_replaced_by_partial_background(self):
        self.c.state(); other=self.below('H-1','Away')
        for n in range(40):
            self.result(f'Synthetic task {n}', 'Synthetic result ' + 'x'*2000)
        for engine in ('chromium','webkit'):
            browser=getattr(self.play,engine).launch(); ctx=browser.new_context(viewport={'width':390,'height':844}); page=ctx.new_page()
            try:
                page.goto(self.url+'#chat/H-1');page.locator('.composer [type=submit]:not([disabled])').wait_for()
                page.wait_for_function('() => answers.has("chats/H-1")')
                before=page.evaluate('() => JSON.parse(answers.get("chats/H-1").text).messages.length')
                page.evaluate("id => { location.hash = '#chat/' + id; }",other)
                page.wait_for_function('id => current?.chat?.id === id && !asking',arg=other)
                self.c.say('H-1',f'Fresh task view {engine}',cards=[])
                page.evaluate('() => { refresh(); }')
                page.wait_for_function('text => answers.get("chats/H-1")?.text.includes(text) && !prefetchRunning',arg=f'Fresh task view {engine}',timeout=15000)
                after=page.evaluate('() => { const a=answers.get("chats/H-1"); return [a?.compact,JSON.parse(a.text).messages.length] }')
                self.assertFalse(after[0]);self.assertGreaterEqual(after[1],before)
            finally: ctx.close();browser.close()

    def test_partial_preview_does_not_place_unread_boundary(self):
        self.c.state(); branch=self.below('H-1','Partial unread')
        self.s._run(lambda db,now: db.executemany('INSERT INTO messages(chat,sender,text,at) VALUES(?,?,?,?)',[(int(branch[2:]),'elm','Synthetic '+('x'*2000),now)]*100))
        for engine in ('chromium','webkit'):
            browser=getattr(self.play,engine).launch();ctx=browser.new_context(viewport={'width':390,'height':844});page=ctx.new_page();pending=[]
            try:
                page.goto(self.url+'#chat/H-1');page.wait_for_function('id => answers.get(`chats/${id}`)?.compact',arg=branch)
                page.route('**/api/chats/'+branch,lambda r:pending.append(r))
                page.evaluate("id => { location.hash = '#chat/' + id; }",branch)
                page.locator('.scroll.early').wait_for()
                self.assertEqual(page.locator('.scroll.early .new-line').count(),0)
            finally:
                for route in pending: route.continue_()
                ctx.close();browser.close()

    def test_foreground_grace_expires_when_detail_never_answers(self):
        self.c.state(); branch=self.below('H-1','Bounded grace')
        for engine in ('chromium','webkit'):
            browser=getattr(self.play,engine).launch();ctx=browser.new_context();page=ctx.new_page();pending=[]
            try:
                page.route('**/api/chats/H-1',lambda r:pending.append(r))
                page.goto(self.url+'#chat/H-1')
                page.wait_for_function('id => answers.has(`chats/${id}`)',arg=branch,timeout=7000)
                self.assertTrue(pending)
            finally:
                for route in pending:route.continue_()
                ctx.close();browser.close()
