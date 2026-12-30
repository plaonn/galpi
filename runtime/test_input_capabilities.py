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


class InputCapabilitiesWebKit(InputCapabilities):
    engine = 'webkit'
