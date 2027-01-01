"""Synthetic owner-screen references; run only this module, not the full UI suite."""

from datetime import datetime, timedelta, timezone

import test_ui


class InternalReferences(test_ui.Page):
    say = test_ui.Written.say
    screen = test_ui.Written.screen

    def setUp(self):
        super().setUp()
        self.c.say("H-1", "처음")

    def test_live_message_card_copy_and_current_title(self):
        target = self.below("H-1", "처음 제목")
        task = self.take("작업 제목")
        watch = self.s.start_watch("elm", "추적 제목", "대상", "조건", 5, datetime.now(timezone.utc) + timedelta(hours=1))["watch"]["id"]
        text = f"참고 #{target} #{task} #{watch} #H-999999"
        ident = self.say(text)
        page = self.screen(344, 800)
        bubble = page.locator(".bubble").filter(has_text="#H-999999").last
        bubble.locator(f'a[href="#chat/{target}"]').wait_for()
        bubble.locator(f'a[href="/{watch}"]').wait_for()
        self.assertEqual(bubble.locator("a").evaluate_all("xs => xs.map(x => [x.textContent, x.getAttribute('href')])"),
                         [["처음 제목", f"#chat/{target}"], ["작업 제목", f"#task/{task}"], ["추적 제목", f"/{watch}"]])
        self.assertIn("#H-999999", bubble.inner_text())
        self.assertEqual(page.evaluate("id => api('chats/H-1').then(d => d.messages.find(m => m.id === id).text)", ident), text)
        self.assertEqual(page.evaluate("t => prose(t).querySelector('a')?.textContent", f"카드 #{target}"), "처음 제목")
        copied = """sel => { const b = [...document.querySelectorAll('.bubble')].find(x => x.textContent.includes('#H-999999'));
          const r = document.createRange(), s = getSelection(); r.selectNodeContents(sel ? b.querySelector('a') : b);
          s.removeAllRanges(); s.addRange(r); const e = new ClipboardEvent('copy', {clipboardData: new DataTransfer(), bubbles: true, cancelable: true});
          (sel ? b.querySelector('a') : b).dispatchEvent(e); s.removeAllRanges(); return [e.defaultPrevented, e.clipboardData.getData('text/plain')]; }"""
        self.assertEqual(page.evaluate(copied, False), [True, text])
        self.assertEqual(page.evaluate(copied, True), [True, f"#{target}"])
        self.c.change("user", target, title="바뀐 제목")
        self.s._run(lambda db, now: db.execute("UPDATE tasks SET title=? WHERE id=?", ("바뀐 작업", int(task[2:]))))
        page.evaluate("() => refresh(true)")
        bubble.locator(f'a[href="#chat/{target}"]').get_by_text("바뀐 제목").wait_for()
        bubble.locator(f'a[href="#task/{task}"]').get_by_text("바뀐 작업").wait_for()
        self.assertLessEqual(bubble.evaluate("e => e.getBoundingClientRect().right"), 344)
        self.assertEqual(self.wrong, [])
        bubble.locator(f'a[href="#chat/{target}"]').tap()
        self.until(f"#chat/{target}", lambda: page.evaluate("location.hash"))

    def test_literal_regions_and_untrusted_titles(self):
        target = self.below("H-1", "<img src=x onerror=alert(1)>")
        page = self.screen()
        text = (f'#{target} "#{target} **굵게**" ‘#{target}’ `#{target}` '
                f'[# {target}](https://example.invalid/#{target}) https://example.invalid/#{target} '
                f'[#{target}][label] ftp://example.invalid/?x=#{target} '
                f'\\#{target} #W-2 #T-999999 #12 x#{target} #{target}abc\n\n'
                f'> 인용 #{target}\n이어진 인용 #{target}\n\n```\n#{target}\n```')
        html = page.evaluate("t => bubble(t, () => {}).innerHTML", text)
        self.assertIn('&lt;img src=x onerror=alert(1)&gt;', html)
        result = page.evaluate("t => { const b = bubble(t, () => {}); return [b.querySelectorAll('[data-written-ref]').length, b.querySelectorAll('img,script').length, b.textContent]; }", text)
        self.assertEqual(result[:2], [1, 0])
        self.assertIn(f'"#{target} 굵게"', result[2])
        self.assertIn('<strong>굵게</strong>', html)
        self.assertIn(f'인용 #{target}', result[2])
        self.assertIn('<blockquote class="md-quote">', html)
        self.assertIn(f'이어진 인용 #{target}', result[2])
        self.assertIn(f'#{target}abc', result[2])
        self.assertEqual(self.wrong, [])

    def test_nested_quote_disallows_resolution_without_disabling_markup(self):
        target = self.below("H-1", "내 제목")
        page = self.screen()
        text = (f"> ## 제목 #{target}\n> - **목록** #{target}\n> > 중첩 #{target}\n"
                f"> | 제목 | 참조 |\n> | --- | --- |\n> | 값 | #{target} |\n\n바깥 #{target}")
        result = page.evaluate("""t => { const b = bubble(t, () => {}); return [b.querySelectorAll('blockquote [data-written-ref]').length,
            b.querySelectorAll('[data-written-ref]').length, b.querySelectorAll('blockquote strong').length,
            b.querySelector('blockquote').textContent]; }""", text)
        self.assertEqual(result[:3], [0, 1, 1])
        self.assertGreaterEqual(result[3].count(f"#{target}"), 4)

    def test_scope_absent_foreign_and_watch_stay_raw(self):
        self.say("확인")
        page = self.screen()
        out = page.evaluate("""() => {
          const s = state, d = current;
          try {
            state = {...s, chats: [{id:'H-1', who:'elm', title:'내 대화'}, {id:'H-2', who:'oak', title:'비밀'}], hidden: []};
            const data = {chat:{id:'H-1', who:'elm'}, tasks:{'T-1':{id:'T-1',worker:'elm',title:'내 작업'}, 'T-2':{id:'T-2',worker:'oak',title:'비밀 작업'}}};
            writtenRefs = indexWrittenRefs(data);
            const b = bubble('#H-1 #H-2 #T-1 #T-2 #W-2 #H-9999', () => {});
            const result = [b.textContent, [...b.querySelectorAll('a')].map(a => a.getAttribute('href'))];
            state = {...state, hidden:['elm']}; result.push(indexWrittenRefs(data).size);
            state = {...state, hidden:[], chats:[]}; result.push(indexWrittenRefs(data).size);
            return result;
          } finally { state = s; current = d; writtenRefs = indexWrittenRefs(d); }
        }""")
        self.assertEqual(out, ["내 대화 #H-2 내 작업 #T-2 #W-2 #H-9999", ["#chat/H-1", "#task/T-1"], 0, 0])
