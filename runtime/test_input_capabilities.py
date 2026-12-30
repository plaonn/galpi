"""Input preferences and viewport behaviour through the synthetic UI."""
from test_ui import Page
from pathlib import Path


class InputCapabilities(Page):
    engine = 'chromium'

    def setUp(self):
        super().setUp()
        if self.engine == 'webkit':
            self.browser = self.play.webkit.launch()
            self.addCleanup(self.browser.close)
        self.c.registered = lambda who: f'the registration of {who}'
        self.c.state()

    def test_enter_preference_and_short_window(self):
        ctx = self.browser.new_context(viewport={'width': 900, 'height': 500}, has_touch=True)
        page = ctx.new_page()
        page.goto(self.url+'#chat/H-1')
        page.locator('.composer [type=submit]:not([disabled])').wait_for()
        self.assertFalse(page.locator('body').evaluate("e => e.classList.contains('writing-space-small')"))
        self.assertTrue(page.locator('.head').is_visible())
        self.assertTrue(page.locator('.composer [type=submit]').is_visible())
        Path('/tmp/galpi-t239-screenshots').mkdir(exist_ok=True)
        page.screenshot(path=f'/tmp/galpi-t239-screenshots/{self.engine}-900x500.png')
        page.locator('#settings-open').tap()
        choice = page.locator('dialog select[aria-label="Enter 키"]')
        self.assertEqual(choice.input_value(), 'default')
        choice.select_option('send')
        page.locator('dialog').get_by_role('button', name='닫기').tap()
        box = page.locator('.composer textarea')
        self.assertEqual(box.evaluate("e => getComputedStyle(e).fontSize"), '16px')
        def taken(extra=''):
            return box.evaluate("(e, extra) => { const k = new KeyboardEvent('keydown', {key:'Enter', bubbles:true, cancelable:true, ...extra}); e.dispatchEvent(k); return k.defaultPrevented; }", extra)
        self.assertTrue(taken({}))
        self.assertFalse(taken({'keyCode': 229}))
        self.assertFalse(taken({'isComposing': True}))
        self.assertFalse(taken({'shiftKey': True}))
        page.reload()
        page.locator('.composer [type=submit]:not([disabled])').wait_for()
        page.locator('#settings-open').tap()
        self.assertEqual(choice.input_value(), 'send')
        choice.select_option('newline')
        page.locator('dialog').get_by_role('button', name='닫기').tap()
        self.assertFalse(taken({}))
        ctx.close()

    def test_visual_viewport_focus_zoom_and_layout_resize(self):
        ctx = self.browser.new_context(viewport={'width': 900, 'height': 800}, has_touch=True)
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        page.goto(self.url+'#chat/H-1')
        page.locator('.composer [type=submit]:not([disabled])').wait_for()
        box = page.locator('.composer textarea')
        box.focus()
        # Simulate the split viewport dimensions a browser can report when the
        # focused editor is obscured. This does not emulate a physical keyboard.
        page.evaluate("""() => { const v=window.visualViewport; window.testHeight=420; window.testScale=1;
          Object.defineProperty(v,'height',{configurable:true,get:()=>window.testHeight});
          Object.defineProperty(v,'scale',{configurable:true,get:()=>window.testScale}); v.dispatchEvent(new Event('resize')); }""")
        body = page.locator('body')
        self.assertTrue(body.evaluate("e => e.classList.contains('writing-space-small')"))
        page.evaluate("() => { window.testScale=2; visualViewport.dispatchEvent(new Event('resize')); }")
        self.assertFalse(body.evaluate("e => e.classList.contains('writing-space-small')"))
        page.evaluate("() => { window.testScale=1; visualViewport.dispatchEvent(new Event('resize')); }")
        box.blur()
        page.wait_for_function("() => !document.body.classList.contains('writing-space-small')")
        page.evaluate("() => { delete visualViewport.height; delete visualViewport.scale; }")
        page.set_viewport_size({'width': 900, 'height': 480})
        box.focus()
        self.assertFalse(body.evaluate("e => e.classList.contains('writing-space-small')"))
        self.assertTrue(page.locator('.composer [type=submit]').is_visible())
        page.set_viewport_size({'width': 760, 'height': 800})
        self.assertTrue(page.locator('.head .list-toggle').is_visible())
        page.wait_for_timeout(250)  # let the breakpoint redraw finish before the editor gains focus
        page.locator('.composer textarea').focus()
        page.set_viewport_size({'width': 760, 'height': 450})
        page.wait_for_function("() => document.body.classList.contains('writing-space-small')")
        self.assertTrue(page.locator('.composer [type=submit]').is_visible())
        page.set_viewport_size({'width': 760, 'height': 800})
        page.wait_for_function("() => !document.body.classList.contains('writing-space-small')")

    def test_file_controls_are_touchable_without_covering_name(self):
        for width in (390, 900):
            with self.subTest(width=width):
                ctx = self.browser.new_context(viewport={'width': width, 'height': 800}, has_touch=True,
                                               is_mobile=width == 390 and self.engine == 'chromium')
                page = ctx.new_page()
                page.set_default_timeout(8000)
                page.goto(self.url+'#chat/H-1')
                page.locator('.composer [type=submit]:not([disabled])').wait_for()
                if width == 390:
                    page.locator('.head .list-toggle').tap()
                give = page.locator('#sidebar .give-open')
                self.assertGreaterEqual(give.bounding_box()['height'], 44)
                self.assertTrue(give.evaluate("e => { const r=e.getBoundingClientRect(), t=document.elementFromPoint(r.left+r.width/2,r.top+r.height/2); return e.contains(t); }"))
                if width == 390:
                    page.locator('.mobile-list-close').tap()
                with page.expect_file_chooser() as chooser:
                    page.get_by_role('button', name='파일 첨부').tap()
                chooser.value.set_files({'name':f'synthetic-{width}.txt', 'mimeType':'text/plain', 'buffer':b'synthetic'})
                remove = page.locator('.tray .tray-remove')
                remove.wait_for()
                def audit(control):
                    return control.evaluate("""e => { const b=e.getBoundingClientRect(), n=e.parentElement.querySelector('.file-meta').getBoundingClientRect();
                      return {width:b.width, height:b.height, clear:b.left >= n.right, hit:document.elementFromPoint(b.left+b.width/2,b.top+b.height/2) === e}; }""")
                self.assertEqual(audit(remove), {'width':44, 'height':44, 'clear':True, 'hit':True})
                page.locator('.composer textarea').fill(f'합성 {width}')
                held = []
                if width == 900:
                    # The earlier width already sent a file. While this send is
                    # in flight, an unqualified .message:last-child can still
                    # identify that older file instead of this submission.
                    page.route('**/api/say/H-1', held.append)
                page.locator('.composer [type=submit]').tap()
                if width == 900:
                    for _ in range(100):
                        if held:
                            break
                        page.wait_for_timeout(20)
                    self.assertEqual(len(held), 1)
                    self.assertEqual(page.locator('.message').last.locator('.bubble').inner_text(), '합성 390')
                    self.assertEqual(page.locator('.message').filter(has=page.locator('.bubble', has_text='합성 900')).count(), 0)
                    held[0].continue_()
                    page.unroute('**/api/say/H-1')
                message = page.locator('#main .scroll:not(.early) .message').filter(has=page.locator('.bubble', has_text=f'합성 {width}'))
                message.wait_for()
                message_id = message.get_attribute('data-message')
                self.assertIsNotNone(message_id)
                more = message.locator('.file-more')
                more.wait_for()
                more.scroll_into_view_if_needed()
                # Resolve the live message and measure its current button in one
                # browser task: redraws can replace nodes between locator calls.
                def live_audit():
                    return page.evaluate("""id => { const m=document.querySelector(`#main .scroll:not(.early) .message[data-message="${CSS.escape(id)}"]`);
                      const e=m?.querySelector('.file-more'), n=e?.parentElement.querySelector('.file-meta');
                      if (!e || !n || !e.isConnected) return null;
                      const b=e.getBoundingClientRect(), t=n.getBoundingClientRect();
                      return {width:b.width, height:b.height, clear:b.left >= t.right,
                        hit:document.elementFromPoint(b.left+b.width/2,b.top+b.height/2) === e,
                        text:m.querySelector('.bubble').textContent, filename:n.querySelector('.file-name').textContent}; }""", message_id)
                expected = {'width':44, 'height':44, 'clear':True, 'hit':True,
                            'text':f'합성 {width}', 'filename':f'synthetic-{width}.txt'}
                self.assertEqual(live_audit(), expected)
                old = more.element_handle()
                page.evaluate('() => draw(true)')
                self.assertFalse(old.evaluate('e => e.isConnected'))
                self.assertEqual(audit(old), {'width':0, 'height':0, 'clear':True, 'hit':False})
                self.assertEqual(live_audit(), expected)
                more.tap()
                page.locator('dialog.file-menu-dialog').wait_for()
                page.locator('dialog').get_by_role('button', name='닫기').tap()
                ctx.close()


class InputCapabilitiesWebKit(InputCapabilities):
    engine = 'webkit'
