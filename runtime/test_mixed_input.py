"""Mouse and touch transitions against disposable synthetic conversations."""
from pathlib import Path
from test_sidebar_ui import SidebarBase
from test_narrow_sidebar_ui import EVERY_BOX


class MixedPinChromium(SidebarBase):
    primary = 'primaryPointerType=4,availablePointerTypes=6,primaryHoverType=2,availableHoverTypes=3'

    def test_hidden_pin_first_touch(self):
        ids = self.grow('합성 비고정 갈래')
        chat = ids['합성 비고정 갈래']
        browser = self.play.chromium.launch(args=['--blink-settings='+self.primary])
        self.addCleanup(browser.close)
        ctx = browser.new_context(viewport={'width':1280, 'height':800})
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        page.set_default_timeout(8000)
        page.goto(self.url+'#chats')
        self.assertEqual(page.evaluate("['(any-pointer:coarse)', '(any-pointer:fine)', '(any-hover:hover)'].map(q => matchMedia(q).matches)"), [True, True, True])
        self.assertEqual(page.evaluate("matchMedia('(pointer:fine)').matches"), self.primary.startswith('primaryPointerType=4'))
        row = page.locator(f'#chats .branch-row:has(.chat-row[href="#chat/{chat}"])')
        row.wait_for()
        page.mouse.move(1200, 10)
        pin = row.locator('.pin-button')
        self.assertEqual(pin.get_attribute('aria-pressed'), 'false')
        self.assertEqual(pin.evaluate('e => getComputedStyle(e).opacity'), '0')
        self.assertEqual(pin.evaluate('e => getComputedStyle(e).pointerEvents'), 'none')
        before = page.evaluate(EVERY_BOX)
        b = pin.bounding_box()
        x, y = b['x']+b['width']/2, b['y']+b['height']/2
        for point in ([x,y], [b['x']-2,y]):
            self.assertTrue(page.evaluate("([x,y]) => !!document.elementFromPoint(x,y)?.closest('.chat-row')", point))
        cdp = ctx.new_cdp_session(page)
        def touch(x, y):
            cdp.send('Input.dispatchTouchEvent', {'type':'touchStart','touchPoints':[{'x':x,'y':y}]})
            cdp.send('Input.dispatchTouchEvent', {'type':'touchEnd','touchPoints':[]})
        touch(x, y)
        page.wait_for_url('**/#chat/'+chat)
        self.assertEqual(pin.get_attribute('aria-pressed'), 'false')
        self.assertEqual(page.evaluate(EVERY_BOX), before)

        # A visible mouse-hover Pin still works; it stays usable by touch once pinned.
        row.hover()
        self.assertEqual(pin.evaluate('e => getComputedStyle(e).opacity'), '1')
        self.assertEqual(pin.evaluate('e => getComputedStyle(e).pointerEvents'), 'auto')
        pin.click()
        page.wait_for_function("id => document.querySelector(`[data-pin=\"${id}\"]`)?.getAttribute('aria-pressed') === 'true'", arg=chat)
        page.mouse.move(1200, 10)
        self.assertEqual(pin.evaluate('e => getComputedStyle(e).opacity'), '1')
        b = pin.bounding_box()
        touch(b['x']+b['width']/2, b['y']+b['height']/2)
        page.wait_for_function("id => document.querySelector(`[data-pin=\"${id}\"]`)?.getAttribute('aria-pressed') === 'false'", arg=chat)

        # An unpinned button remains keyboard-reachable even when not hovered.
        page.keyboard.press('Tab')
        pin.focus()
        self.assertTrue(pin.evaluate("e => e.matches(':focus-visible')"))
        self.assertEqual(pin.evaluate('e => getComputedStyle(e).opacity'), '1')
        page.keyboard.press('Enter')
        page.wait_for_function("id => document.querySelector(`[data-pin=\"${id}\"]`)?.getAttribute('aria-pressed') === 'true'", arg=chat)
        self.assertEqual(page.evaluate(EVERY_BOX), before)


class MixedPinCoarse(MixedPinChromium):
    primary = 'primaryPointerType=2,availablePointerTypes=6,primaryHoverType=1,availableHoverTypes=3'


class MixedInput(SidebarBase):
    engine = 'chromium'
    primary = 'primaryPointerType=4,availablePointerTypes=6,primaryHoverType=2,availableHoverTypes=3'

    def test_touch_mouse_menu_pin_and_row(self):
        ids = self.grow('합성 갈래')
        if self.engine == 'chromium':
            browser = self.play.chromium.launch(args=['--blink-settings='+self.primary])
            self.addCleanup(browser.close)
        else:
            browser = self.browser
        # Playwright's has_touch emulation overrides the configured mixed media
        # capabilities in Chromium. Send CDP touch input without that override.
        ctx = browser.new_context(viewport={'width':1280, 'height':800}, has_touch=self.engine == 'webkit')
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        page.goto(self.url + '#chats')
        if self.engine == 'chromium':
            self.assertEqual(page.evaluate("['(any-pointer:coarse)', '(any-pointer:fine)', '(any-hover:hover)'].map(x=>matchMedia(x).matches)"), [True, True, True])
            if page.evaluate("matchMedia('(pointer:fine)').matches"):
                give = page.locator('#give-open')
                hit = give.evaluate("""e => { const r=e.getBoundingClientRect(), x=r.left+r.width/2;
                  const others=[...e.parentElement.querySelectorAll('button')].filter(b=>b!==e && b.checkVisibility());
                  return {height:r.height, hits:[r.top-2,r.bottom+2].map(y => e.contains(document.elementFromPoint(x,y))),
                    neighbors:others.every(b => { const a=b.getBoundingClientRect(); return b.contains(document.elementFromPoint(a.left+a.width/2,a.top+a.height/2)); })}; }""")
                self.assertEqual(hit, {'height':38, 'hits':[True, True], 'neighbors':True})
            cdp = ctx.new_cdp_session(page)
            def tap_at(x, y):
                cdp.send('Input.dispatchTouchEvent', {'type':'touchStart','touchPoints':[{'x':x,'y':y}]})
                cdp.send('Input.dispatchTouchEvent', {'type':'touchEnd','touchPoints':[]})
        else:
            def tap_at(x, y):
                page.touchscreen.tap(x, y)
        def tap(locator):
            b = locator.bounding_box()
            tap_at(b['x']+b['width']/2, b['y']+b['height']/2)
        row = page.locator(f'#chats .branch-row:has(.chat-row[href="#chat/{ids["합성 갈래"]}"])')
        row.wait_for()
        more = row.locator('.row-more')
        before = page.evaluate(EVERY_BOX)
        more_before = more.bounding_box()
        self.assertIn('더보기', more.get_attribute('aria-label'))
        pin = row.locator('.pin-button')
        pin_time = row.evaluate("r => { const p=r.querySelector('.pin-mark').getBoundingClientRect(), t=r.querySelector('time').getBoundingClientRect(); return p.right <= t.left; }")
        self.assertTrue(pin_time)
        def mouse_on_row():
            if self.engine == 'chromium':
                row.hover()
            else:  # macOS headless WebKit does not hit-test a Playwright mouse here
                row.evaluate("e => e.dispatchEvent(new PointerEvent('pointermove', {bubbles:true, pointerType:'mouse'}))")
        mouse_on_row()
        self.assertTrue(row.evaluate("e => e.classList.contains('mouse-over')"))
        self.assertEqual(page.evaluate(EVERY_BOX), before)
        self.assertEqual(pin.evaluate("e => getComputedStyle(e).opacity"), '1')
        # First touch on the menu after mouse hover opens it, including when the
        # browser hit-tests the link before touch presentation is applied.
        b = more.bounding_box()
        tap_at(b['x']+b['width']/2, b['y']+b['height']/2)
        menu = page.locator('.row-menu:popover-open')
        menu.wait_for()
        self.assertIn('Pin 하기', menu.get_by_role('menuitem').all_inner_texts())
        self.assertGreaterEqual(menu.get_by_role('menuitem').first.bounding_box()['height'], 44)
        Path('/tmp/galpi-t239-mixed').mkdir(exist_ok=True)
        page.screenshot(path=f'/tmp/galpi-t239-mixed/{self.engine}-{self.primary[:20]}-menu.png')
        page.keyboard.press('Escape')
        self.assertEqual(page.evaluate(EVERY_BOX), before)
        self.assertEqual(page.evaluate("() => document.activeElement?.getAttribute('data-more')"), ids['합성 갈래'])
        self.assertEqual(more.bounding_box(), more_before)
        page.keyboard.press('Enter')
        menu.wait_for()
        page.keyboard.press('Escape')
        page.evaluate('document.activeElement.blur()')
        # Return to mouse input away from the row, so the next finger begins on
        # the hidden menu location rather than on an already revealed button.
        page.mouse.move(1200, 10)
        if self.engine == 'webkit':
            page.evaluate("document.body.dispatchEvent(new PointerEvent('pointermove', {bubbles:true, pointerType:'mouse'}))")
        b = more.bounding_box()
        if self.engine == 'chromium':
            x, y = b['x']+b['width']/2, b['y']+b['height']/2
            one, two = {'x':x, 'y':y, 'id':1}, {'x':x-30, 'y':y, 'id':2}
            cdp.send('Input.dispatchTouchEvent', {'type':'touchStart','touchPoints':[one]})
            cdp.send('Input.dispatchTouchEvent', {'type':'touchStart','touchPoints':[one,two]})
            cdp.send('Input.dispatchTouchEvent', {'type':'touchEnd','touchPoints':[one]})
            cdp.send('Input.dispatchTouchEvent', {'type':'touchEnd','touchPoints':[]})
            self.assertEqual(page.locator('.row-menu:popover-open').count(), 0)
            self.assertTrue(page.url.endswith('#chats'))
            page.mouse.move(1200, 10)
            cdp.send('Input.dispatchTouchEvent', {'type':'touchStart','touchPoints':[{'x':x,'y':y}]})
            cdp.send('Input.dispatchTouchEvent', {'type':'touchMove','touchPoints':[{'x':x,'y':y+35}]})
            cdp.send('Input.dispatchTouchEvent', {'type':'touchEnd','touchPoints':[]})
            self.assertEqual(page.locator('.row-menu:popover-open').count(), 0)
            self.assertTrue(page.url.endswith('#chats'))
            page.mouse.move(1200, 10)
            b = more.bounding_box()
        tap_at(b['x']+b['width']/2, b['y']+b['height']/2)
        menu.wait_for()
        tap(menu.get_by_role('menuitem', name='Pin 하기'))
        page.wait_for_function("id => document.querySelector(`[data-pin=\"${id}\"]`)?.getAttribute('aria-pressed') === 'true'", arg=ids['합성 갈래'])
        self.assertEqual(page.evaluate(EVERY_BOX), before)
        mouse_on_row()
        self.assertEqual(page.evaluate(EVERY_BOX), before)
        # A finger arriving over a visible mouse-only shortcut navigates the row.
        if self.engine == 'chromium':
            shortcut = row.locator('.put')
            b = shortcut.bounding_box()
            self.assertTrue(page.evaluate("([x,y]) => !!document.elementFromPoint(x,y).closest('.put')", [b['x']+b['width']/2, b['y']+b['height']/2]))
            tap(shortcut)
        else:
            tap(row.locator('.chat-row strong'))
        page.wait_for_url('**/#chat/' + ids['합성 갈래'])
        page.screenshot(path=f'/tmp/galpi-t239-mixed/{self.engine}-1280.png')

    def test_narrow_row_menu_target_and_cancel(self):
        ids = self.grow('짧은 합성 갈래')
        ctx = self.browser.new_context(viewport={'width':390, 'height':800}, has_touch=True,
                                       is_mobile=self.engine == 'chromium')
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        page.set_default_timeout(6000)
        page.goto(self.url + '#chat/H-1')
        page.locator('.head .list-toggle').tap()
        row = page.locator(f'#sidebar .branch-row:has(.chat-row[href="#chat/{ids["짧은 합성 갈래"]}"])')
        row.wait_for()
        more = row.locator('.row-more')
        boxes = row.evaluate("""r => { const b=e=>e.getBoundingClientRect(), m=b(r.querySelector('.row-more')),
          t=b(r.querySelector('strong')), p=b(r.querySelector('.pin-mark')); return {w:m.width,h:m.height,
          titleClear:m.top >= t.bottom-1 || m.left >= t.right, pinClear:m.left >= p.right || m.top >= p.bottom}; }""")
        self.assertEqual(boxes, {'w':44, 'h':28, 'titleClear':True, 'pinClear':True})
        more.tap()
        menu = page.locator('.row-menu:popover-open')
        menu.wait_for()
        self.assertIn('Pin 하기', menu.get_by_role('menuitem').all_inner_texts())
        Path('/tmp/galpi-t239-mixed').mkdir(exist_ok=True)
        page.screenshot(path=f'/tmp/galpi-t239-mixed/{self.engine}-390-menu.png')
        page.evaluate("() => document.addEventListener('keyup', e => { if (e.key === 'Escape') window.restoredMore = document.activeElement?.dataset.more; }, {once:true})")
        page.keyboard.press('Escape')
        self.assertEqual(page.locator('.row-more[aria-expanded=true]').count(), 0)
        self.assertEqual(page.evaluate('() => window.restoredMore'), ids['짧은 합성 갈래'])
        self.assertTrue(page.url.endswith('#chat/H-1'))


class MixedInputWebKit(MixedInput):
    engine = 'webkit'


class MixedInputCoarse(MixedInput):
    primary = 'primaryPointerType=2,availablePointerTypes=6,primaryHoverType=1,availableHoverTypes=3'
