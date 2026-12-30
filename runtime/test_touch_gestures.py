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
            page.evaluate('''([x,y,dx,dy,cancel]) => {
              const el = document.elementFromPoint(x,y);
              const point = (x,y) => ({identifier:4,target:el,clientX:x,clientY:y});
              const fire = (name,list,t) => { const e=new Event(name,{bubbles:true,cancelable:true}); Object.defineProperties(e,{touches:{value:list},targetTouches:{value:list},changedTouches:{value:[t]}}); el.dispatchEvent(e); };
              let t=point(x,y); fire('touchstart',[t],t);
              for(let n=1;n<=5;n++){ t=point(x+dx*n/5,y+dy*n/5); fire('touchmove',[t],t); }
              fire(cancel?'touchcancel':'touchend',[],t);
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
          const p=(id,x)=>({identifier:id,target:el,clientX:x,clientY:y});
          const fire=(name,touches,changed)=>{ const e=new Event(name,{bubbles:true,cancelable:true}); Object.defineProperties(e,{touches:{value:touches},changedTouches:{value:changed}}); el.dispatchEvent(e); };
          const a=p(1,x), b=p(2,x+20), moved=p(1,x+90);
          fire('touchstart',[a],[a]); fire('touchstart',[a,b],[b]); fire('touchmove',[moved,b],[moved]); fire('touchend',[],[moved]);
          fire('touchstart',[a],[a]); fire('touchmove',[moved],[moved]);
          el.dispatchEvent(new PointerEvent('pointercancel',{bubbles:true,pointerType:'touch'})); fire('touchend',[],[moved]);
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

class TouchGesturesWebKit(TouchGestures):
    engine='webkit'
