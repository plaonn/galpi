"""Gestures against a disposable synthetic Galpi server."""
from pathlib import Path
import time
from test_mobile_nav import MobileNav


class Finger:
    """One touch whose event times are chosen here, so velocity does not depend on how fast the runner is.

    Chromium takes real CDP touch input. WebKit has no such input in Playwright, so it gets
    PointerEvents carrying the same coordinates and times; native scroll and pinch are not exercised there.
    """

    def __init__(self, page, engine):
        self.page, self.cdp = page, None
        if engine == 'chromium':
            self.cdp = page.context.new_cdp_session(page)

    def _send(self, kind, x=0, y=0, ms=0):
        if self.cdp:
            name = {'pointerdown': 'touchStart', 'pointermove': 'touchMove',
                    'pointerup': 'touchEnd', 'pointercancel': 'touchCancel'}[kind]
            points = [{'x': x, 'y': y}] if name in ('touchStart', 'touchMove') else []
            self.cdp.send('Input.dispatchTouchEvent',
                          {'type': name, 'touchPoints': points, 'timestamp': self.base + ms / 1000})
            return
        self.page.evaluate("""([kind,x,y,ms]) => {
          if (kind === 'pointerdown') window.__finger = { el: document.elementFromPoint(x,y), base: performance.now(), x, y };
          const f = window.__finger;
          if (kind === 'pointermove') { f.x = x; f.y = y; }
          const e = new PointerEvent(kind, { bubbles: true, cancelable: true, pointerId: 4, pointerType: 'touch',
            isPrimary: true, clientX: f.x, clientY: f.y });
          Object.defineProperty(e, 'timeStamp', { value: f.base + ms });
          (f.el.isConnected ? f.el : document.querySelector('#main')).dispatchEvent(e);
        }""", [kind, x, y, ms])

    def down(self, x, y):
        self.base = time.time()
        self._send('pointerdown', x, y)

    def move(self, x, y, ms):
        self._send('pointermove', x, y, ms)

    def up(self, ms, cancel=False):
        self._send('pointercancel' if cancel else 'pointerup', ms=ms)

    def path(self, x, y, points, cancel=False, rest=0):
        """points: (dx, dy, ms) relative to the start. rest holds still before lifting."""
        self.down(x, y)
        for dx, dy, ms in points:
            self.move(x + dx, y + dy, ms)
        self.up(points[-1][2] + (rest or 1), cancel)


class TouchGestures(MobileNav):
    def finger(self, page):
        if not hasattr(page, '_finger'):
            page._finger = Finger(page, self.engine)
        return page._finger

    def swipe(self, page, x, y, dx, dy=0, cancel=False, screenshot=None, ms=200, rest=200):
        """An even drag over ms. By default the finger stops before lifting, so only distance counts."""
        finger = self.finger(page)
        finger.down(x, y)
        for n in range(1, 6):
            finger.move(x + dx * n / 5, y + dy * n / 5, ms * n / 5)
        if screenshot:
            page.screenshot(path=screenshot)
        finger.up(ms + (rest or 1), cancel)
        page.wait_for_timeout(250)

    def drawn(self, page):
        """Wait until the transform scheduled for the last move has been applied."""
        page.evaluate('() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))')

    def replying(self, page):
        return page.locator('.foot .replying').count()

    def clear_reply(self, page):
        page.locator('.foot .replying button').tap()
        page.locator('.foot .replying').wait_for(state='detached')

    def drawer_open(self, page):
        return page.locator('body').evaluate("e => e.classList.contains('mobile-list-open')")

    def test_reply_touch_at_all_layout_widths_and_row_link_close(self):
        self.c.say('H-1', '합성 터치 입력', cards=[])
        for width in (390, 700, 760, 761, 900, 1280):
            with self.subTest(width=width, engine=self.engine):
                ctx = self.browser.new_context(viewport={'width': width, 'height': 720}, has_touch=True,
                                               is_mobile=self.engine == 'chromium')
                page = self.open_page(width=width, height=720, url=self.url+'#chat/H-1', context=ctx)
                self.live_chat(page)
                bubble = page.locator('.message .bubble').last
                bubble.scroll_into_view_if_needed()
                for dx in (90, -90):
                    b = bubble.bounding_box()
                    self.swipe(page, b['x'] + b['width']/2, b['y'] + b['height']/2, dx)
                    self.assertEqual(self.replying(page), 1)
                    self.clear_reply(page)
                if width <= 760:
                    page.locator('.head .list-toggle').tap()
                    row = page.locator('#sidebar .chat-row[aria-current]').first
                    row.wait_for(state='visible')
                    b = row.bounding_box()
                    self.swipe(page, min(width-30, b['x']+b['width']*0.7), b['y']+b['height']/2, -100)
                    self.assertFalse(self.drawer_open(page))
                    self.assertTrue(page.url.endswith('#chat/H-1'))
                Path('/tmp/galpi-t239-screenshots').mkdir(exist_ok=True)
                page.screenshot(path=f'/tmp/galpi-t239-screenshots/{self.engine}-{width}.png')
                ctx.close()

    def test_touch_reply_and_drawer_geometry(self):
        self.c.say('H-1', '합성 메시지: 스와이프 테스트', cards=[])
        for width in (320,390,700):
            with self.subTest(width=width, engine=self.engine):
                ctx=self.browser.new_context(viewport={'width':width,'height':720},has_touch=True, is_mobile=self.engine == 'chromium')
                page=self.open_page(width=width,height=720,url=self.url+'#chat/H-1',context=ctx)
                self.live_chat(page)
                bubble=page.locator('.message .bubble').last
                bubble.scroll_into_view_if_needed()
                def center():
                    b=bubble.bounding_box()
                    return max(40,min(width-40,b['x']+b['width']/2)),b['y']+b['height']/2
                x,y=center(); before=page.evaluate('history.length')
                top=page.locator('#main .scroll').evaluate('e => e.scrollTop')
                for dx in (25,-25):
                    self.swipe(page,x,y,dx)
                    self.assertEqual(page.locator('.foot .replying').count(),0)
                self.assertEqual(page.locator('.message.picked').count(),0)
                self.assertEqual(page.locator('#main .scroll').evaluate('e => e.scrollTop'),top)
                for dx in (85,-85):
                    shot = None
                    if self.engine == 'chromium' and dx == 85:
                        Path('/tmp/galpi-touch-synthetic').mkdir(exist_ok=True)
                        page.screenshot(path=f'/tmp/galpi-touch-synthetic/before-{width}.png')
                        shot = f'/tmp/galpi-touch-synthetic/reply-drag-{width}.png'
                    self.swipe(page,x,y,dx,screenshot=shot)
                    self.assertEqual(page.locator('.foot .replying').count(),1)
                    self.clear_reply(page)
                    bubble=page.locator('.message .bubble').last; x,y=center()
                self.swipe(page,x,y,85,cancel=True)
                self.assertEqual(page.locator('.foot .replying').count(),0)
                self.swipe(page,x,y,15,100)
                self.assertEqual(page.locator('.foot .replying').count(),0)
                h=page.locator('.head-text').bounding_box()
                shot = f'/tmp/galpi-touch-synthetic/drawer-drag-{width}.png' if self.engine == 'chromium' else None
                self.swipe(page,max(40,h['x']+5),h['y']+h['height']/2,100,screenshot=shot)
                self.assertTrue(page.locator('body').evaluate("e => e.classList.contains('mobile-list-open')"))
                self.swipe(page,width-50,700,-100)
                self.assertFalse(page.locator('body').evaluate("e => e.classList.contains('mobile-list-open')"))
                self.assertEqual(page.evaluate('history.length'),before)
                page.close()

    def test_interactive_and_edge_guards(self):
        self.c.say('H-1', '합성 본문\n\n```\n' + 'wide-content-' * 60 + '\n```', cards=[])
        ctx=self.browser.new_context(viewport={'width':390,'height':720},has_touch=True, is_mobile=self.engine == 'chromium')
        page=self.open_page(width=390,height=720,url=self.url+'#chat/H-1',context=ctx)
        self.live_chat(page)
        bubble=page.locator('.message .bubble').last
        wide=bubble.locator('.md-wide').first
        wide.scroll_into_view_if_needed()
        b=wide.bounding_box()
        self.swipe(page,max(130,b['x']+150),b['y']+b['height']/2,-100)
        if self.engine == 'chromium':
            self.assertGreater(wide.evaluate('e => e.scrollLeft'),0)
        self.assertEqual(page.locator('.foot .replying').count(),0)
        self.assertFalse(page.locator('body').evaluate("e => e.classList.contains('mobile-list-open')"))
        ta=page.locator('.composer textarea').bounding_box()
        self.swipe(page,ta['x']+30,ta['y']+ta['height']/2,100)
        self.assertFalse(page.locator('body').evaluate("e => e.classList.contains('mobile-list-open')"))
        self.swipe(page,5,100,130)
        self.assertFalse(page.locator('body').evaluate("e => e.classList.contains('mobile-list-open')"))
        page.close()

    def test_multitouch_pointer_cancel_and_selection(self):
        self.c.say('H-1', '합성 선택 및 취소', cards=[])
        ctx=self.browser.new_context(viewport={'width':390,'height':720},has_touch=True,is_mobile=self.engine == 'chromium')
        page=self.open_page(width=390,height=720,url=self.url+'#chat/H-1',context=ctx)
        self.live_chat(page)
        bubble=page.locator('.message .bubble').last
        bubble.scroll_into_view_if_needed()
        page.evaluate("""() => {
          const el=document.querySelector('.message:last-child .bubble') || [...document.querySelectorAll('.message .bubble')].at(-1);
          const r=el.getBoundingClientRect(), x=r.left+r.width/2, y=r.top+r.height/2;
          const fire=(name,id,cx,cy)=>el.dispatchEvent(new PointerEvent(name,{
            bubbles:true,cancelable:true,pointerId:id,pointerType:'touch',isPrimary:id===1,clientX:cx,clientY:cy
          }));
          // Multi-touch (second finger down) cancels active gesture
          fire('pointerdown',1,x,y); fire('pointerdown',2,x+20,y);
          fire('pointermove',1,x+90,y); fire('pointerup',1,x+90,y); fire('pointerup',2,x+20,y);
          // pointercancel cancels active gesture
          fire('pointerdown',1,x,y); fire('pointermove',1,x+90,y);
          fire('pointercancel',1,x+90,y); fire('pointerup',1,x+90,y);
        }""")
        self.assertEqual(page.locator('.foot .replying').count(),0)
        page.evaluate("""() => { const el=[...document.querySelectorAll('.message .bubble')].at(-1); const r=document.createRange(); r.selectNodeContents(el); getSelection().removeAllRanges(); getSelection().addRange(r); }""")
        b=bubble.bounding_box(); self.swipe(page,b['x']+b['width']/2,b['y']+b['height']/2,-90)
        self.assertEqual(page.locator('.foot .replying').count(),0)
        page.close()

    def test_empty_chat_cancel_does_not_mark_seen_or_add_history(self):
        ctx=self.browser.new_context(viewport={'width':390,'height':720},has_touch=True,is_mobile=self.engine == 'chromium')
        page=self.open_page(width=390,height=720,url=self.url+'#chat/H-1',context=ctx)
        self.live_chat(page)
        seen=[]
        page.on('request', lambda r: seen.append(r.url) if '/api/seen' in r.url else None)
        history=page.evaluate('history.length')
        self.swipe(page,220,300,40)
        self.swipe(page,220,300,100,cancel=True)
        self.assertFalse(page.locator('body').evaluate("e => e.classList.contains('mobile-list-open')"))
        self.assertEqual(page.evaluate('history.length'),history)
        self.assertEqual(seen,[])
        self.swipe(page,220,300,120)
        self.assertTrue(page.locator('body').evaluate("e => e.classList.contains('mobile-list-open')"))
        page.close()

    def test_reduced_motion_panel_settles(self):
        ctx=self.browser.new_context(viewport={'width':390,'height':720},has_touch=True,is_mobile=self.engine == 'chromium',reduced_motion='reduce')
        page=self.open_page(width=390,height=720,url=self.url+'#chat/H-1',context=ctx)
        self.live_chat(page)
        self.swipe(page,200,300,100)
        self.assertTrue(page.locator('body').evaluate("e => e.classList.contains('mobile-list-open')"))
        self.assertEqual(page.locator('#sidebar').evaluate("e => getComputedStyle(e).transitionDuration"),'0s')
        page.close()

    def test_gradual_follow_reversal_flick_interrupted_drawer_and_redraw(self):
        for i in range(6):
            self.c.say('H-1', f'합성 연속 추적 메시지 {i + 1}', cards=[])
        ctx=self.browser.new_context(viewport={'width':390,'height':720},has_touch=True,is_mobile=self.engine == 'chromium',device_scale_factor=2)
        page=self.open_page(width=390,height=720,url=self.url+'#chat/H-1',context=ctx)
        self.live_chat(page)
        finger=self.finger(page)
        def tx_of(sel):
            return page.evaluate("""(sel) => {
              const el=document.querySelector(sel);
              if(!el) return 0;
              const t=getComputedStyle(el).transform;
              const m=t && t.match(/matrix\\(([^)]+)\\)/);
              return m ? Number(m[1].split(',')[4]) || 0 : 0;
            }""", sel)
        def bubble_center():
            b=page.locator('.message .bubble').last
            b.scroll_into_view_if_needed()
            box=b.bounding_box()
            return box['x']+box['width']/2, box['y']+box['height']/2

        # 1. Gradual 2-3px moves track early and across multiple frames
        x, y = bubble_center()
        finger.down(x, y)
        tracked=[]
        cur=0
        for i, step in enumerate([2]*5 + [3]*22):
            cur += step
            finger.move(x+cur, y+1, 16*(i+1))
            self.drawn(page)
            tx=tx_of('.message:last-of-type .bubble')
            if abs(tx) > 0.5:
                tracked.append((cur, round(tx, 1)))
        finger.up(16*28)
        page.wait_for_timeout(250)
        self.assertTrue(tracked)
        self.assertLessEqual(tracked[0][0], 12)
        self.assertGreaterEqual(len({round(t) for _, t in tracked}), 10)
        self.assertEqual(self.replying(page), 1)
        self.clear_reply(page)

        # 2. Reversal cancels reply and returns bubble cleanly
        x, y = bubble_center()
        finger.path(x, y, [(dx, 0, 16*(i+1)) for i, dx in enumerate((16, 40, 72, 42, 16, 6))])
        page.wait_for_timeout(250)
        self.assertEqual(self.replying(page), 0)
        self.assertEqual(tx_of('.message:last-of-type .bubble'), 0)

        # 3. DOM redraw mid-drag preserves bubble identity, transform, and reply action
        x, y = bubble_center()
        finger.down(x, y)
        for idx, dx in enumerate((12, 24, 36, 54, 76)):
            finger.move(x+dx, y, 16*(idx+1))
            self.drawn(page)
            if idx == 2:
                page.evaluate('() => draw(true)')
        tx_mid = tx_of('.message:last-of-type .bubble')
        finger.up(96)
        page.wait_for_timeout(250)
        self.assertGreater(tx_mid, 40)
        self.assertEqual(self.replying(page), 1)
        self.assertEqual(page.evaluate("() => [...document.querySelectorAll('.bubble')].filter(b => b.style.transform || b.classList.contains('swipe-reply')).length"), 0)
        self.clear_reply(page)

        # 4. Fast short flick opens/closes drawer (< 80px distance) and mid-settle re-drag reverses it
        hb=page.locator('.head-text').bounding_box()
        hx, hy = max(40, hb['x']+10), hb['y']+hb['height']/2
        def drag(x, y, dxs, step):
            finger.path(x, y, [(dx, 0, step*(i+1)) for i, dx in enumerate(dxs)])
        drag(hx, hy, (14, 28, 42, 56), 10)
        page.wait_for_timeout(300)
        self.assertTrue(self.drawer_open(page))
        drag(320, 400, (-14, -28, -42, -56), 10)
        page.wait_for_timeout(300)
        self.assertFalse(self.drawer_open(page))

        # Mid-settle rapid re-drag: start opening, then 40ms later drag closed
        drag(hx, hy, (25, 60, 110), 16)
        page.wait_for_timeout(40)
        drag(320, 400, (-25, -65, -120), 16)
        page.wait_for_timeout(300)
        self.assertFalse(self.drawer_open(page))
        page.close()

    def test_slow_short_drag_flick_hold_and_reversal(self):
        self.c.say('H-1', '합성 메시지: 속도 판정', cards=[])
        for width in (320,390,700):
            with self.subTest(width=width, engine=self.engine):
                ctx=self.browser.new_context(viewport={'width':width,'height':720},has_touch=True,is_mobile=self.engine == 'chromium')
                page=self.open_page(width=width,height=720,url=self.url+'#chat/H-1',context=ctx)
                self.live_chat(page)
                bubble=page.locator('.message .bubble').last
                bubble.scroll_into_view_if_needed()
                finger=self.finger(page)
                def reply_after(points, **kw):
                    b=bubble.bounding_box()
                    finger.path(max(80,min(width-100,b['x']+b['width']/2)), b['y']+b['height']/2, points, **kw)
                    page.wait_for_timeout(250)
                    return self.replying(page)
                def even(dx, ms):
                    return [(dx*n/5, 0, ms*n/5) for n in range(1,6)]
                for sign in (1,-1):
                    # Short of the 56px commit distance (64px of finger travel): only speed can commit it.
                    self.assertEqual(reply_after(even(44*sign, 400)), 0, 'slow short drag')
                    self.assertEqual(reply_after(even(30*sign, 30)), 0, 'fast but too short')
                    self.assertEqual(reply_after(even(44*sign, 60), rest=200), 0, 'quick drag, then held still')
                    self.assertEqual(reply_after(even(85*sign, 60), cancel=True), 0, 'cancelled flick')
                    back=[(dx*sign, 0, 16*(i+1)) for i, dx in enumerate((40, 72, 30, 0, -24))]
                    self.assertEqual(reply_after(back), 0, 'flicked back a little past the start')
                    self.assertEqual(reply_after(even(44*sign, 60)), 1, 'intended flick')
                    self.clear_reply(page)
                    bubble=page.locator('.message .bubble').last
                    self.assertEqual(reply_after(even(90*sign, 600)), 1, 'slow long drag')
                    self.clear_reply(page)
                    bubble=page.locator('.message .bubble').last
                h=page.locator('.head-text').bounding_box()
                hx, hy = max(40,h['x']+5), h['y']+h['height']/2
                finger.path(hx, hy, even(40, 400))
                page.wait_for_timeout(300)
                self.assertFalse(self.drawer_open(page), 'slow short drag')
                finger.path(hx, hy, even(56, 60))
                page.wait_for_timeout(300)
                self.assertTrue(self.drawer_open(page), 'intended flick')
                page.close()

    def test_scroll_pinch_and_attachment_are_left_to_the_browser(self):
        self.c.registered={'elm':'first'}.get
        held=self.c.reserve('H-1', '합성-첨부.txt', 5)
        self.c.part_path(held['stored']).write_bytes(b'words')
        ref=self.c.stage(held)['id']
        for i in range(8):
            self.c.say('H-1', f'합성 스크롤 {i} ' + '긴 문장 ' * 30, cards=[])
        self.c.say('H-1', '합성 첨부', files=[ref], cards=[])
        for width in (320,390,700):
            with self.subTest(width=width, engine=self.engine):
                ctx=self.browser.new_context(viewport={'width':width,'height':720},has_touch=True,is_mobile=self.engine == 'chromium')
                page=self.open_page(width=width,height=720,url=self.url+'#chat/H-1',context=ctx)
                self.live_chat(page)
                action=lambda s: page.locator(s).last.evaluate('e => getComputedStyle(e).touchAction')
                for selector in ('#main .scroll', '#main .head', '.message > .bubble'):
                    self.assertEqual(action(selector), 'pan-y pinch-zoom', selector)
                # Both spellings are the same value; Chromium reports the short one.
                self.assertIn(action('.message .files'), ('pan-x pan-y pinch-zoom', 'manipulation'))

                files=page.locator('.message .files').last
                files.scroll_into_view_if_needed()
                f=files.bounding_box()
                for dx in (90,-90):
                    self.swipe(page, f['x']+f['width']/2, f['y']+f['height']/2, dx, ms=60, rest=0)
                    self.assertEqual(self.replying(page), 0)
                    self.assertFalse(self.drawer_open(page))

                if self.engine == 'chromium':  # only real touch input can move or zoom the page
                    top=lambda: page.locator('#main .scroll').evaluate('e => e.scrollTop')
                    before=top()
                    page.evaluate("() => { window.__held = []; addEventListener('touchmove', e => __held.push(e.defaultPrevented)); }")
                    held=lambda: page.evaluate('() => __held.splice(0)')
                    self.swipe(page, width/2, 300, 12, 200)
                    self.assertNotIn(True, held(), 'vertical scroll')
                    self.assertLess(top(), before)
                    self.assertEqual(self.replying(page), 0)
                    cdp=self.finger(page).cdp
                    def two(kind, spread):
                        points=[{'x':width/2-spread,'y':400,'id':1},{'x':width/2+spread,'y':400,'id':2}]
                        cdp.send('Input.dispatchTouchEvent', {'type':kind,'touchPoints':points if spread else []})
                    two('touchStart', 25)
                    for n in range(1,9):
                        two('touchMove', 25+12*n)
                        page.wait_for_timeout(20)
                    two('touchEnd', 0)
                    page.wait_for_timeout(300)
                    self.assertGreater(page.evaluate('visualViewport.scale'), 1)
                    self.assertNotIn(True, held(), 'pinch')
                    self.assertEqual(self.replying(page), 0)
                    self.assertFalse(self.drawer_open(page))
                page.close()

    def test_a_locked_swipe_holds_the_touch_so_it_cannot_become_a_fling(self):
        self.c.say('H-1', '합성 메시지: 밀기', cards=[])
        ctx=self.browser.new_context(viewport={'width':390,'height':720},has_touch=True,is_mobile=self.engine == 'chromium')
        page=self.open_page(width=390,height=720,url=self.url+'#chat/H-1',context=ctx)
        self.live_chat(page)
        bubble=page.locator('.message .bubble').last
        bubble.scroll_into_view_if_needed()
        b=bubble.bounding_box()
        x, y = max(40,min(290,b['x']+b['width']/2)), b['y']+b['height']/2
        # Listen on the node the finger starts on: its touch events still arrive there after a redraw removes it.
        page.evaluate("""() => { window.__held = []; addEventListener('touchstart', e => {
          window.__node = e.target; e.target.addEventListener('touchmove', m => __held.push(m));
        }, {once: true}); }""")
        finger=self.finger(page)
        finger.down(x, y)
        # Synthetic PointerEvents carry no touch stream, so WebKit is sent the touch events a browser would.
        webkit=self.engine == 'webkit'
        if webkit:
            page.evaluate("([x,y]) => document.elementFromPoint(x,y).dispatchEvent(new Event('touchstart', {bubbles:true, cancelable:true}))", [x,y])
        def held(*moves):
            for dx, ms in moves:
                finger.move(x+dx, y, ms)
                self.drawn(page)
                if webkit:
                    page.evaluate("() => { __node.dispatchEvent(new Event('touchmove', {bubbles:true, cancelable:true})); }")
            # Read after dispatch has finished, when every listener on the way has had its turn.
            return page.evaluate('() => __held.splice(0).map(e => e.defaultPrevented)')
        before=held((20,16), (40,32))
        self.assertIn(True, before, 'locked swipe')
        page.evaluate('() => draw(true)')
        self.assertFalse(page.evaluate('() => __node.isConnected'), 'the redraw replaced the node under the finger')
        after=held((60,48), (80,64))
        self.assertTrue(after)
        self.assertNotIn(False, after, 'still held after the redraw')
        finger.up(80)
        page.wait_for_timeout(250)
        if webkit:
            self.assertFalse(page.evaluate("() => !__node.dispatchEvent(new Event('touchmove', {bubbles:true, cancelable:true}))"),
                             'no gesture, nothing held')
        page.close()

class TouchGesturesWebKit(TouchGestures):
    engine='webkit'
