"""Synthetic regression for the shared pin column and agreed row actions."""
import os
import re
from pathlib import Path
from test_narrow_sidebar_ui import NarrowSidebarRows, STABILITY
from test_sidebar_ui import SidebarBase


class AgreedSidebar(SidebarBase):
    names = NarrowSidebarRows.names
    open_entry = NarrowSidebarRows.open_entry
    resize_left_to = NarrowSidebarRows.resize_left_to

    def test_agreed_controls_and_project_chooser(self):
        ids = self.grow('합성 상위', ('합성 하위', '합성 상위'), ('합성 깊은 갈래', '합성 하위'))
        self.c.pin(ids['합성 깊은 갈래'], True)
        project = self.c.project('elm', '합성 프로젝트')['id']
        ctx = self.browser.new_context(viewport={'width': 1280, 'height': 850})
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        errors = []
        page.on('pageerror', lambda e: errors.append(str(e)))
        page.goto(self.url + '#chats')
        row = lambda name: page.locator('.branch-row:visible', has=page.locator('strong', has_text=re.compile('^' + re.escape(name) + '$')))
        row('합성 깊은 갈래').wait_for()
        for width in (235, 280, 390):
            self.resize_left_to(page, width)
            page.wait_for_timeout(100)
            r = row('합성 하위')
            page.mouse.move(1200, 5)
            page.evaluate('document.activeElement.blur()')
            before = page.evaluate(STABILITY)
            r.locator('.row-more').focus()
            self.assertEqual(page.evaluate(STABILITY), before)
            self.assertEqual(r.locator('.row-acts > button').evaluate_all('(xs) => xs.filter(x => x.checkVisibility({opacityProperty:true})).map(x => x.className)'), ['sprout', 'put', 'row-more'])
            # Playwright WebKit on this host does not deliver a desktop hover.
            if self.engine == 'chromium':
                page.evaluate('document.activeElement.blur()')
                r.hover()
                self.assertEqual(page.evaluate(STABILITY), before)
                self.assertEqual(r.locator('.row-acts > button').evaluate_all('(xs) => xs.filter(x => x.checkVisibility({opacityProperty:true})).map(x => x.className)'), ['sprout', 'put', 'row-more'])
            r.locator('.row-more').press('Enter')
            self.assertEqual(page.locator('.row-menu:popover-open [role=menuitem]').all_inner_texts(), ['새 갈래 시작하기', '완료하기', 'Pin 하기'])
            page.keyboard.press('Escape')
        pin = row('합성 하위').locator('.pin-button')
        pin.focus()
        page.keyboard.press('Enter')
        self.until(True, lambda: next(c for c in self.c.state()['chats'] if c['id'] == ids['합성 하위']).get('pinned', False))
        row('합성 하위').locator('.pin-button.pinned').wait_for()
        row('elm').locator('.sprout.stays').focus()
        page.keyboard.press('Enter')
        dialog = page.locator('dialog[open]')
        self.assertEqual(dialog.locator('.project').count(), 1)
        self.assertTrue(dialog.get_by_role('button', name='새 갈래 시작하기').is_visible())
        self.assertTrue(dialog.get_by_role('button', name='‘합성 프로젝트’ 프로젝트 고치기').is_visible())
        dialog.locator('.project > button').first.focus()
        page.keyboard.press('Enter')
        self.assertIn(project, page.url)
        self.assertEqual(errors, [])
        out = os.environ.get('GALPI_SYNTHETIC_SCREENSHOTS')
        if out:
            Path(out).mkdir(parents=True, exist_ok=True)
            page.goto(self.url + '#chats')
            row('합성 하위').locator('.row-more').focus()
            page.wait_for_timeout(100)
            page.screenshot(path=str(Path(out) / f'{self.engine}-desktop.png'))

    def test_mobile_menu_and_pin_at_narrow_widths(self):
        ids = self.grow('합성 갈래', ('합성 하위', '합성 갈래'))
        self.c.pin(ids['합성 하위'], True)
        for width in (235, 280, 390):
            page, row = self.open_entry(width, mobile=True)
            r = row('합성 하위')
            self.assertTrue(r.locator('.pin-button.pinned').is_visible())
            self.assertFalse(r.locator('.sprout').is_visible())
            more = r.locator('.row-more')
            more.focus()
            more.press('Enter')
            self.assertEqual(page.locator('.row-menu:popover-open [role=menuitem]').all_inner_texts(), ['새 갈래 시작하기', '완료하기', 'Pin 해제'])
            out = os.environ.get('GALPI_SYNTHETIC_SCREENSHOTS')
            if out:
                Path(out).mkdir(parents=True, exist_ok=True)
                page.screenshot(path=str(Path(out) / f'{self.engine}-{width}.png'))
            page.context.close()

    def test_touch_unpinned_pin_is_hidden_but_menu_works(self):
        ids = self.grow('합성 비고정 갈래')
        page, row = self.open_entry(390, mobile=True)
        self.assertTrue(page.evaluate("matchMedia('(any-pointer: coarse)').matches && !matchMedia('(any-hover: hover)').matches"))
        r = row('합성 비고정 갈래')
        pin = r.locator('.pin-button')
        self.assertFalse(pin.is_visible())
        self.assertEqual(pin.evaluate("e => getComputedStyle(e).display"), 'none')
        more = r.locator('.row-more')
        more.tap()
        menu = page.locator('.row-menu:popover-open')
        menu.get_by_role('menuitem', name='Pin 하기').tap()
        self.until(True, lambda: next(c for c in self.c.state()['chats'] if c['id'] == ids['합성 비고정 갈래']).get('pinned', False))
        r.locator('.pin-button.pinned').wait_for(state='visible')
        more.focus()
        more.press('Enter')
        menu.get_by_role('menuitem', name='Pin 해제').focus()
        page.keyboard.press('Enter')
        self.until(False, lambda: next(c for c in self.c.state()['chats'] if c['id'] == ids['합성 비고정 갈래']).get('pinned', False))
        r.locator('.pin-button:not(.pinned)').wait_for(state='hidden')
        page.context.close()

    ANCHOR = """r => { const row = r.getBoundingClientRect(), i = r.querySelector('.row-more svg, .who-more svg').getBoundingClientRect(),
      b = r.querySelector('.row-more, .who-more').getBoundingClientRect();
      return {width: row.width, glyph: [row.right - (i.left + i.width / 2), r.classList.contains('root') ? i.top + i.height / 2 - row.top : row.bottom - (i.top + i.height / 2)],
        target: [b.width, b.height]}; }"""
    PIN = """r => { const p = r.querySelector('.pin-button'), v = p.querySelector('svg'), s = getComputedStyle(p);
      return [s.opacity, s.color, getComputedStyle(v).transform, v.getAttribute('fill'), getComputedStyle(v).fill, v.getBoundingClientRect().width]; }"""

    def states(self):
        ids = self.grow('합성 상위', ('합성 하위', '합성 상위'), ('합성 고정', '합성 하위'))
        self.c.pin(ids['합성 고정'], True)
        return ids

    def test_one_anchor_and_two_pin_states(self):
        self.states()
        for width in (235, 280, 390):
            touch, row = self.open_entry(width, mobile=True)
            want = {n: row(n).evaluate(self.ANCHOR) for n in ('elm', '합성 상위', '합성 하위', '합성 고정')}
            self.assertFalse(row('합성 하위').locator('.pin-button').is_visible())
            self.assertTrue(row('합성 고정').locator('.pin-button').is_visible())
            self.shot(touch, f'{width}-mobile')
            touch.context.close()

            ctx = self.browser.new_context(viewport={'width': width, 'height': 850})
            page = ctx.new_page()
            page.goto(self.url + '#chats')
            row = lambda name: page.locator('.chats .branch-row:visible', has=page.locator('strong', has_text=re.compile('^' + name + '$')))
            row('합성 고정').wait_for()
            page.wait_for_timeout(100)
            for name, mobile in want.items():
                got = row(name).evaluate(self.ANCHOR)
                self.assertAlmostEqual(got['width'], mobile['width'], delta=.5, msg=name)
                for a, b in zip(got['glyph'], mobile['glyph']):
                    self.assertAlmostEqual(a, b, delta=.5, msg=(width, name, got, mobile))
            idle, on = row('합성 하위').evaluate(self.PIN), row('합성 고정').evaluate(self.PIN)
            self.assertEqual((idle[0], on[0], on[2], idle[5] > 14, on[5]), ('0', '1', 'none', True, 14))
            self.assertNotEqual(idle[1], on[1])
            self.assertNotEqual(idle[2], 'none')
            self.assertEqual(idle[4], 'none')
            self.assertEqual(on[4], 'none')  # pinned is told by angle and colour, not by a solid shape
            before = page.evaluate(STABILITY)
            if self.engine == 'chromium':
                r = row('합성 하위')
                r.locator('.chat-row').hover(position={'x': 8, 'y': 8})
                self.assertEqual(r.evaluate(self.PIN)[0], '1')
                self.assertEqual(page.evaluate(STABILITY), before)
                self.shot(page, f'{width}-hover')
                # every step of the way from the ⋯ to the pin stays on this row
                a, b = (r.locator(s).bounding_box() for s in ('.row-more', '.pin-button'))
                x0, y0, x1, y1 = a['x'] + a['width'] / 2, a['y'] + a['height'] / 2, b['x'] + b['width'] / 2, b['y'] + b['height'] / 2
                for step in range(41):
                    page.mouse.move(x0 + (x1 - x0) * step / 40, y0 + (y1 - y0) * step / 40)
                    self.assertEqual((r.evaluate('r => r.matches(":hover")'), r.evaluate(self.PIN)[0]), (True, '1'), step)
                page.mouse.move(width - 2, 800)
            more = row('합성 하위').locator('.row-more')
            row('합성 하위').locator('.put').focus()
            page.keyboard.press('Alt+Tab' if self.engine == 'webkit' else 'Tab')  # WebKit on macOS tabs to buttons with Alt
            self.assertTrue(more.evaluate('e => e.matches(":focus-visible")'))
            self.assertEqual(row('합성 하위').evaluate(self.PIN)[0], '1')
            self.assertEqual(page.evaluate(STABILITY), before)
            self.shot(page, f'{width}-keyboard')
            page.keyboard.press('Enter')
            page.locator('.row-menu:popover-open').wait_for()
            page.keyboard.press('Escape')
            self.assertEqual(page.locator('.row-menu:popover-open').count(), 0)
            self.assertTrue(more.evaluate('e => e === document.activeElement'))
            ctx.close()

    # the pin against the time of its row: left of it, centred on its first line, inside the line below the name
    PLACE = """r => { const b = e => e.getBoundingClientRect(), p = b(r.querySelector('.pin-button svg')), words = r.querySelector('time > span:last-child'),
      g = document.createRange(); g.selectNodeContents(words); const t = g.getClientRects()[0], s = b(r.querySelector('.row-sub'));
      return {gap: t.left - p.right, off: (p.top + p.height / 2) - (t.top + t.height / 2), left: p.left - s.left, over: p.right - s.right,
        list: getComputedStyle(r.closest('.chats')).paddingLeft}; }"""
    STILL = """r => ['strong', 'time', '.node, .arrow'].map(s => { const a = r.querySelector(s).getBoundingClientRect(), o = r.getBoundingClientRect();
      return (s === 'time' ? [a.x, a.y - o.y] : [a.x, a.y - o.y, a.width, a.height]).map(Math.round); })"""

    def test_pin_stands_left_of_the_time(self):
        names = ['합성 일', '합성 이', '합성 삼', '합성 사', '합성 긴 제목이 두 줄까지 접히는 다섯째 갈래의 이름']
        ids = self.grow(names[0], *zip(names[1:], names))
        for name in names:
            self.c.pin(ids[name], True)
        for width, mobile in ((235, True), (280, True), (320, True), (390, True), (1280, False)):
            page, row = self.open_entry(width, mobile=mobile)
            for name in names:
                with self.subTest(width=width, name=name):
                    got = row(name).evaluate(self.PLACE)
                    self.assertTrue(0 <= got['gap'] <= 6, got)
                    self.assertLessEqual(abs(got['off']), 1, got)
                    self.assertGreaterEqual(got['left'], -.5, got)
                    self.assertLessEqual(got['over'], 0, got)
                    self.assertEqual(got['list'], '10px')
            # putting the pin away and back moves neither the node, the name nor the time
            still = row(names[2]).evaluate(self.STILL)
            for pinned, css in ((False, '.pin-button:not(.pinned)'), (True, '.pin-button.pinned')):
                self.c.pin(ids[names[2]], pinned)
                page.evaluate('refresh()')
                row(names[2]).locator(css).wait_for(state='attached')
                self.assertEqual(row(names[2]).evaluate(self.STILL), still, (width, pinned))
            page.context.close()

    def shot(self, page, name):
        out = os.environ.get('GALPI_SYNTHETIC_SCREENSHOTS')
        if out:
            Path(out).mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(Path(out) / f'{self.engine}-{name}.png'), clip={'x': 0, 'y': 0, 'width': page.viewport_size['width'], 'height': 330})

    def test_wide_screen_states(self):
        self.states()
        ctx = self.browser.new_context(viewport={'width': 1280, 'height': 420})
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        page.goto(self.url + '#chats')
        row = page.locator('.chats .branch-row', has=page.locator('strong', has_text='합성 하위')).last
        row.wait_for()
        for width in (235, 280, 390):
            self.resize_left_to(page, width)
            page.evaluate('document.activeElement.blur()')
            if self.engine == 'chromium':
                row.locator('.chat-row').hover(position={'x': 8, 'y': 8})
            else:
                row.locator('.row-more').focus()
            got = row.evaluate(self.ANCHOR)['glyph']
            self.assertAlmostEqual(got[0], 24, delta=.5)
            self.assertAlmostEqual(got[1], 16, delta=.5)
            out = os.environ.get('GALPI_SYNTHETIC_SCREENSHOTS')
            if out:
                page.screenshot(path=str(Path(out) / f'{self.engine}-wide-{width}.png'), clip={'x': 0, 'y': 0, 'width': width + 1, 'height': 330})


class AgreedSidebarWebKit(AgreedSidebar):
    engine = 'webkit'
