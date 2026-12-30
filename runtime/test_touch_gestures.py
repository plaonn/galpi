"""Gestures against a disposable synthetic Galpi server."""
from pathlib import Path
from test_mobile_nav import MobileNav

class TouchGestures(MobileNav):
    def swipe(self, page, x, y, dx, dy=0, cancel=False, screenshot=None):
        if self.engine == 'chromium':
            c = page.context.new_cdp_session(page)
            c.send('Input.dispatchTouchEvent', {'type':'touchStart','touchPoints':[{'x':x,'y':y}]})
            for n in range(1, 6):
                c.send('Input.dispatchTouchEvent', {'type':'touchMove','touchPoints':[{'x':x+dx*n/5,'y':y+dy*n/5}]})
            if screenshot: page.screenshot(path=screenshot)
            c.send('Input.dispatchTouchEvent', {'type':'touchCancel' if cancel else 'touchEnd','touchPoints':[]})
            c.detach()
        else:
            # WebKit Playwright has no CDP Input.dispatchTouchEvent; dispatch synthetic
            # PointerEvents with explicit timestamp progression (limitations noted in report).
            page.evaluate('''([x,y,dx,dy,cancel]) => {
              const el = document.elementFromPoint(x,y);
              if (!el) return;
              const fire = (name,cx,cy) => el.dispatchEvent(new PointerEvent(name,{
                bubbles:true,cancelable:true,pointerId:4,pointerType:'touch',isPrimary:true,clientX:cx,clientY:cy
              }));
              fire('pointerdown',x,y);
              for(let n=1;n<=5;n++) fire('pointermove',x+dx*n/5,y+dy*n/5);
              fire(cancel?'pointercancel':'pointerup',x+dx,y+dy);
            }''',[x,y,dx,dy,cancel])
        page.wait_for_timeout(250)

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
                    page.locator('.foot .replying button').tap()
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
        if self.engine != 'chromium':
            self.skipTest('Realistic multi-frame CDP touch cadence is Chromium-only')
        for i in range(6):
            self.c.say('H-1', f'합성 연속 추적 메시지 {i + 1}', cards=[])
        ctx=self.browser.new_context(viewport={'width':390,'height':720},has_touch=True,is_mobile=True,device_scale_factor=2)
        page=self.open_page(width=390,height=720,url=self.url+'#chat/H-1',context=ctx)
        self.live_chat(page)
        cdp=ctx.new_cdp_session(page)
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
        cdp.send('Input.dispatchTouchEvent', {'type':'touchStart','touchPoints':[{'x':x,'y':y}]})
        tracked=[]
        cur=0
        for step in [2,2,2,2,2,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3]:
            cur += step
            cdp.send('Input.dispatchTouchEvent', {'type':'touchMove','touchPoints':[{'x':x+cur,'y':y+1}]})
            page.wait_for_timeout(16)
            tx=tx_of('.message:last-of-type .bubble')
            if abs(tx) > 0.5:
                tracked.append((cur, round(tx, 1)))
        cdp.send('Input.dispatchTouchEvent', {'type':'touchEnd','touchPoints':[]})
        page.wait_for_timeout(240)
        self.assertTrue(tracked)
        self.assertLessEqual(tracked[0][0], 12)
        self.assertGreaterEqual(len({round(t) for _, t in tracked}), 10)
        self.assertEqual(page.locator('.foot .replying').count(), 1)
        page.locator('.foot .replying button').tap()

        # 2. Reversal cancels reply and returns bubble cleanly
        x, y = bubble_center()
        cdp.send('Input.dispatchTouchEvent', {'type':'touchStart','touchPoints':[{'x':x,'y':y}]})
        for dx in (16, 40, 72, 42, 16, 6):
            cdp.send('Input.dispatchTouchEvent', {'type':'touchMove','touchPoints':[{'x':x+dx,'y':y}]})
            page.wait_for_timeout(16)
        cdp.send('Input.dispatchTouchEvent', {'type':'touchEnd','touchPoints':[]})
        page.wait_for_timeout(240)
        self.assertEqual(page.locator('.foot .replying').count(), 0)
        self.assertEqual(tx_of('.message:last-of-type .bubble'), 0)

        # 3. DOM redraw mid-drag preserves bubble identity, transform, and reply action
        x, y = bubble_center()
        cdp.send('Input.dispatchTouchEvent', {'type':'touchStart','touchPoints':[{'x':x,'y':y}]})
        for idx, dx in enumerate((12, 24, 36, 54, 76)):
            cdp.send('Input.dispatchTouchEvent', {'type':'touchMove','touchPoints':[{'x':x+dx,'y':y}]})
            page.wait_for_timeout(16)
            if idx == 2:
                page.evaluate('() => draw(true)')
        tx_mid = tx_of('.message:last-of-type .bubble')
        cdp.send('Input.dispatchTouchEvent', {'type':'touchEnd','touchPoints':[]})
        page.wait_for_timeout(240)
        self.assertGreater(tx_mid, 40)
        self.assertEqual(page.locator('.foot .replying').count(), 1)
        self.assertEqual(page.evaluate("() => [...document.querySelectorAll('.bubble')].filter(b => b.style.transform || b.classList.contains('swipe-reply')).length"), 0)
        page.locator('.foot .replying button').tap()

        # 4. Fast short flick opens/closes drawer (< 80px distance) and mid-settle re-drag reverses it
        hb=page.locator('.head-text').bounding_box()
        hx, hy = max(40, hb['x']+10), hb['y']+hb['height']/2
        cdp.send('Input.dispatchTouchEvent', {'type':'touchStart','touchPoints':[{'x':hx,'y':hy}]})
        for dx in (14, 28, 42, 56):
            cdp.send('Input.dispatchTouchEvent', {'type':'touchMove','touchPoints':[{'x':hx+dx,'y':hy}]})
            page.wait_for_timeout(10)
        cdp.send('Input.dispatchTouchEvent', {'type':'touchEnd','touchPoints':[]})
        page.wait_for_timeout(280)
        self.assertTrue(page.locator('body').evaluate("e => e.classList.contains('mobile-list-open')"))
        cdp.send('Input.dispatchTouchEvent', {'type':'touchStart','touchPoints':[{'x':320,'y':400}]})
        for dx in (-14, -28, -42, -56):
            cdp.send('Input.dispatchTouchEvent', {'type':'touchMove','touchPoints':[{'x':320+dx,'y':400}]})
            page.wait_for_timeout(10)
        cdp.send('Input.dispatchTouchEvent', {'type':'touchEnd','touchPoints':[]})
        page.wait_for_timeout(280)
        self.assertFalse(page.locator('body').evaluate("e => e.classList.contains('mobile-list-open')"))

        # Mid-settle rapid re-drag: start opening, then 40ms later drag closed
        cdp.send('Input.dispatchTouchEvent', {'type':'touchStart','touchPoints':[{'x':hx,'y':hy}]})
        for dx in (25, 60, 110):
            cdp.send('Input.dispatchTouchEvent', {'type':'touchMove','touchPoints':[{'x':hx+dx,'y':hy}]})
            page.wait_for_timeout(16)
        cdp.send('Input.dispatchTouchEvent', {'type':'touchEnd','touchPoints':[]})
        page.wait_for_timeout(40)
        cdp.send('Input.dispatchTouchEvent', {'type':'touchStart','touchPoints':[{'x':320,'y':400}]})
        for dx in (-25, -65, -120):
            cdp.send('Input.dispatchTouchEvent', {'type':'touchMove','touchPoints':[{'x':320+dx,'y':400}]})
            page.wait_for_timeout(16)
        cdp.send('Input.dispatchTouchEvent', {'type':'touchEnd','touchPoints':[]})
        page.wait_for_timeout(300)
        self.assertFalse(page.locator('body').evaluate("e => e.classList.contains('mobile-list-open')"))
        cdp.detach()
        page.close()

class TouchGesturesWebKit(TouchGestures):
    engine='webkit'
