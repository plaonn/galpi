"""Synthetic regression for refreshing references while the user interacts."""
import test_reference_lookup


class Retention(test_reference_lookup.References):
    def test_refresh_keeps_interaction_in_both_engines(self):
        self.say(f"참조 #{self.watch} #W-999999\n\n| 긴 제목 | 값 |\n|---|---|\n|" + "가나다라마바사" * 40 + "|값|")
        chrome = self.browser
        for kind in ("chromium", "webkit"):
            self.browser = chrome if kind == "chromium" else self.play.webkit.launch()
            if kind == "webkit": self.addCleanup(self.browser.close)
            page = self.screen(344, 800)
            bubble = page.locator(".bubble").filter(has_text="#W-999999").last
            bubble.locator(f'a[href="/{self.watch}"]').wait_for()
            page.evaluate("""() => { const b = [...document.querySelectorAll('.bubble')].find(x => x.textContent.includes('#W-999999'));
              window.savedBubble = b; const s=getSelection(), r=document.createRange(); r.selectNodeContents(b.querySelector('a')); s.removeAllRanges(); s.addRange(r); }""")
            self.c.say(self.other, "다른 갈래의 합성 메시지")
            page.evaluate("() => refresh()")
            page.wait_for_timeout(300)
            self.assertTrue(page.evaluate("() => savedBubble.isConnected && String(getSelection()).length > 0"), kind)
            self.assertEqual(page.evaluate("""() => { const a=savedBubble.querySelector('a'), e=new ClipboardEvent('copy', {clipboardData:new DataTransfer(),bubbles:true,cancelable:true}); a.dispatchEvent(e); return e.clipboardData.getData('text/plain'); }"""), f"#{self.watch}")
            page.evaluate("() => getSelection().removeAllRanges()")
            table = bubble.locator('.md-table')
            table.evaluate("e => { e.scrollLeft = 100; e.focus(); window.savedTable = e; }")
            before = table.evaluate("e => e.scrollLeft")
            page.evaluate("() => refresh()")
            page.wait_for_timeout(200)
            self.assertTrue(page.evaluate("() => savedTable.isConnected && document.activeElement === savedTable"), kind)
            self.assertEqual(table.evaluate("e => e.scrollLeft"), before)
            bubble.evaluate("e => { window.savedBubble = e; }")
            box = bubble.locator(f'a[href="/{self.watch}"]').bounding_box()
            page.mouse.move(box['x'] + 3, box['y'] + 3)
            page.mouse.down()
            page.evaluate("() => refresh()")
            page.wait_for_timeout(200)
            self.assertTrue(page.evaluate("() => savedBubble.isConnected"), kind)
            page.mouse.up()
            page.context.close()
        self.browser = chrome

    def test_hidden_then_shown_discards_and_reloads(self):
        self.say(f"참조 #{self.watch}")
        page = self.screen()
        page.locator(f'a[href="/{self.watch}"]').first.wait_for()
        self.c.hide("elm", True)
        page.evaluate("() => refresh()")
        page.wait_for_function("() => state.hidden.includes('elm')")
        page.wait_for_function("id => !document.querySelector(`.bubble a[href=\"/${id}\"]`)", arg=self.watch)
        self.c.hide("elm", False)
        page.evaluate("() => refresh()")
        page.locator(f'a[href="/{self.watch}"]').first.wait_for()

    def test_reply_during_pending_refresh_keeps_resolved_title(self):
        self.say(f"새로 읽는 중 참조 #{self.watch}")
        chrome = self.browser
        for kind in ("chromium", "webkit"):
            self.browser = chrome if kind == "chromium" else self.play.webkit.launch()
            if kind == "webkit": self.addCleanup(self.browser.close)
            page = self.screen(344, 800)
            link = page.locator(f'.bubble a[href="/{self.watch}"]').last
            link.wait_for()
            page.wait_for_function("() => underway === 0")
            page.evaluate("""() => { const real = window.fetch.bind(window);
              const gate = new Promise(resolve => { window.releaseReferenceRefresh = resolve; });
              window.beforeReferenceTurn = turn;
              window.fetch = (path, opts) => typeof path === 'string' &&
                (path.startsWith('/api/state') || path.startsWith('/api/chats/H-1'))
                ? gate.then(() => real(path, opts)) : real(path, opts);
              refresh(true); }""")
            page.wait_for_function("() => turn > beforeReferenceTurn && writtenLookup?.turn < turn")
            page.evaluate("""() => { const m = current.messages.find(x => x.text.includes('새로 읽는 중 참조'));
              selectReply(current.chat.id, m); }""")
            self.assertEqual(link.count(), 1, kind)
            page.get_by_role("button", name="답장 취소").click()
            self.assertEqual(link.count(), 1, kind)
            page.evaluate("async () => { releaseReferenceRefresh(); await newest; }")
            self.assertEqual(link.inner_text(), "같은 비서 추적", kind)
            page.context.close()
        self.browser = chrome
