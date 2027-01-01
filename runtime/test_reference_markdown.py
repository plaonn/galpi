"""Synthetic Markdown regressions around reference protection."""
import test_ui


class MarkdownReferences(test_ui.Page):
    say = test_ui.Written.say
    screen = test_ui.Written.screen
    html = test_ui.Written.html

    def setUp(self):
        super().setUp()
        self.c.say("H-1", "처음")

    def test_literal_ranges_keep_existing_markup(self):
        self.say("시작")
        page = self.screen()
        cases = ["**www.example.com**", "[**굵게**][1]", "**ftp://example.com/a**", "[말](https://example.com), **뒤**"]
        result = self.html(page, *cases)
        self.assertEqual(result, ['<strong>www.example.com</strong>', '[<strong>굵게</strong>][1]', '<strong>ftp://example.com/a</strong>', '<a href="https://example.com/" title="https://example.com/" target="_blank" rel="noopener noreferrer">말</a>, <strong>뒤</strong>'])

    def test_reference_ranges_and_nested_markup_in_both_engines(self):
        target = self.below("H-1", "합성 제목")
        self.say("시작")
        chrome = self.browser
        for kind in ("chromium", "webkit"):
            self.browser = chrome if kind == "chromium" else self.play.webkit.launch()
            if kind == "webkit": self.addCleanup(self.browser.close)
            page = self.screen()
            texts = [f"[**#{target}**][1]", f"**ftp://x.invalid/?q=#{target}**", f"***www.example.com*** #{target}", f"[말](https://example.com), #{target}", f"**slack://channel/#{target}**"]
            got = page.evaluate("ts => ts.map(t => {const b=bubble(t,()=>{}); return [b.innerHTML,b.querySelectorAll('[data-written-ref]').length];})", texts)
            self.assertIn(f"<strong>#{target}</strong>", got[0][0], kind)
            self.assertIn(f"<strong>ftp://x.invalid/?q=#{target}</strong>", got[1][0], kind)
            self.assertIn("<strong><em>www.example.com</em></strong>", got[2][0], kind)
            self.assertIn(f"<strong>slack://channel/#{target}</strong>", got[4][0], kind)
            self.assertEqual([x[1] for x in got], [0, 0, 1, 1, 0], kind)
            page.context.close()
        self.browser = chrome

    def test_long_dotted_and_hyphenated_words_stay_bounded(self):
        self.say("시작")
        page = self.screen()
        result = page.evaluate("""() => ['a.'.repeat(10000), 'a-'.repeat(10000), 'www.'.repeat(5000)].map(t => {
          const start=performance.now(), b=bubble(t,()=>{}); return [Math.round(performance.now()-start),b.textContent===t]; })""")
        self.assertTrue(all(ms < 400 and same for ms, same in result), result)

    def test_unhandled_particle_partial_copy_and_bidi_are_observable(self):
        self.say("시작")
        page = self.screen()
        result = page.evaluate("""() => {
          const old=writtenRefs; try {
            writtenRefs=new Map([['H-1',{title:'가나다\\u202eXYZ',href:'#chat/H-1'}]]);
            const particle=bubble('#H-1을',()=>{}), b=bubble('#H-1',()=>{}); main.append(b);
            const a=b.querySelector('a'), r=document.createRange(), s=getSelection(); r.setStart(a.firstChild,0); r.setEnd(a.firstChild,2); s.removeAllRanges(); s.addRange(r);
            const e=new ClipboardEvent('copy',{clipboardData:new DataTransfer(),bubbles:true,cancelable:true}); a.dispatchEvent(e);
            const out=[particle.textContent,particle.querySelectorAll('a').length,e.defaultPrevented,String(s),a.textContent.includes('\\u202e')];
            s.removeAllRanges(); b.remove(); return out;
          } finally {writtenRefs=old;} }""")
        self.assertEqual(result, ["#H-1을", 0, False, "가나", True])
