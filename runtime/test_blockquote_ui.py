"""Synthetic blockquote rendering in conversation messages and card bodies."""
from contextlib import closing
import time
import unittest

from test_ui import Page, sync_playwright

F = '`' * 3


@unittest.skipUnless(sync_playwright, 'playwright is not installed')
class Blockquote(Page):
    def setUp(self):
        super().setUp()
        self.c.say('H-1', '처음')
        webkit = self.play.webkit.launch()
        self.addCleanup(webkit.close)
        self.engines = [('chromium', self.browser), ('webkit', webkit)]

    def say(self, text):
        with closing(self.s._connect()) as db:
            now = int(time.time())
            ident = db.execute("INSERT INTO messages(chat,sender,text,at,handled_at,how) VALUES(1,'elm',?,?,?,'noted')", (text, now, now)).lastrowid
            db.commit()
        return ident

    def screen(self, browser, width):
        context = browser.new_context(viewport={'width': width, 'height': 900}, has_touch=width < 500, is_mobile=width < 500)
        self.addCleanup(context.close)
        page = context.new_page()
        self.errors, self.requests = [], []
        page.on('pageerror', lambda error: self.errors.append(str(error)))
        page.on('dialog', lambda dialog: (self.errors.append('dialog'), dialog.dismiss()))
        page.on('request', lambda req: self.requests.append(req.url))
        page.goto(self.url + '#chat/H-1')
        page.locator('.bubble').first.wait_for()
        return page

    def test_message_quote_structure_copy_safety_and_code(self):
        text = ('앞\n> 첫 **강조**와 [안전](https://example.invalid/path)\n계속되는 줄\n> 셋째\n>\n'
                '> 두 번째 문단 <img src=x onerror=alert(1)> [위험](javascript:alert(1))\n'
                '> > 안쪽\n> > 다음\n>\n> ' + F + 'text\n> > 코드 원문\n> ' + F + '\n뒤')
        ident = self.say(text)
        literal = F + 'text\n> 인용 아님\n' + F
        self.say(literal)
        for engine, browser in self.engines:
            for width in (390, 1280):
                with self.subTest(engine=engine, width=width):
                    page = self.screen(browser, width)
                    bubble = page.locator('.bubble', has_text='첫 강조').first
                    quote = bubble.locator('blockquote.md-quote').first
                    self.assertEqual(bubble.locator('blockquote').count(), 2)
                    self.assertIn('첫 강조와 안전\n계속되는 줄\n셋째', quote.inner_text())
                    self.assertEqual(quote.locator('blockquote').inner_text(), '안쪽\n다음')
                    self.assertIn('<img src=x onerror=alert(1)>', quote.inner_text())
                    self.assertEqual(quote.locator('img, script').count(), 0)
                    self.assertEqual(quote.locator('a').count(), 1)
                    self.assertEqual(quote.locator('a').get_attribute('href'), 'https://example.invalid/path')
                    self.assertEqual(quote.locator('pre code').inner_text(), '> 코드 원문')
                    self.assertEqual(page.locator('.bubble', has_text='인용 아님').locator('pre code').inner_text(), '> 인용 아님')
                    self.assertEqual(page.locator('.bubble', has_text='인용 아님').locator('blockquote').count(), 0)
                    self.assertIn('뒤', bubble.inner_text())
                    with closing(self.s._connect()) as db:
                        self.assertEqual(db.execute('SELECT text FROM messages WHERE id=?', (ident,)).fetchone()[0], text)
                    copy = page.evaluate('''() => { const b = [...document.querySelectorAll('.bubble')].find(e => e.textContent.includes('첫 강조'));
                        const sel = getSelection(); sel.selectAllChildren(b);
                        const e = new ClipboardEvent('copy', {clipboardData: new DataTransfer(), bubbles: true, cancelable: true});
                        b.dispatchEvent(e); const result = [e.defaultPrevented, e.clipboardData?.getData('text/plain')]; sel.removeAllRanges(); return result; }''')
                    self.assertTrue(copy[0])
                    if engine == 'chromium':
                        self.assertEqual(copy[1], text)
                    partial = quote.locator('strong').evaluate("""e => { const sel = getSelection(); sel.selectAllChildren(e);
                      const copy = new ClipboardEvent('copy', {clipboardData: new DataTransfer(), bubbles: true, cancelable: true});
                      e.dispatchEvent(copy); const result = [copy.defaultPrevented, String(sel)]; sel.removeAllRanges(); return result; }""")
                    self.assertEqual(partial, [False, '강조'])
                    self.assertEqual(self.errors, [])
                    self.assertEqual([u for u in self.requests if not u.startswith((self.url, 'blob:' + self.url))], [])
                    page.context.close()

    def test_existing_rich_content_works_in_a_quote(self):
        text = '> 수식 $x^2$\n>\n> ' + F + 'mermaid\n> flowchart LR\n> A --> B\n> ' + F
        self.say(text)
        for engine, browser in self.engines:
            for width in (390, 1280):
                with self.subTest(engine=engine, width=width):
                    page = self.screen(browser, width)
                    quote = page.locator('.bubble blockquote.md-quote').last
                    self.assertEqual(quote.locator('math').count(), 1)
                    figure = quote.locator('.md-figure')
                    figure.locator('img').wait_for(timeout=10000)
                    self.assertEqual(figure.get_attribute('data-state'), 'done')
                    self.assertEqual(figure.locator('pre code').text_content(), 'flowchart LR\nA --> B')
                    self.assertEqual(self.errors, [])
                    self.assertEqual([u for u in self.requests if not u.startswith((self.url, 'blob:' + self.url))], [])
                    page.context.close()

    def test_plain_comparisons_escaping_and_depth(self):
        self.say('x')
        for engine, browser in self.engines:
            with self.subTest(engine=engine):
                page = self.screen(browser, 390)
                result = page.evaluate('''() => {
                  const cases = ['2 > 1', '\\\\> literal', '> a\\ncontinued\\n> b', '> a\\n>\\n> b', '> '.repeat(12) + 'deep', '- > list quote', '> > nested\\nlazy', '> > ```\\n> > code\\noutside'];
                  return cases.map(t => { const e = bubble(t, () => {}); return [e.textContent, e.querySelectorAll('blockquote').length]; });
                }''')
                self.assertEqual(result[0], ['2 > 1', 0])
                self.assertEqual(result[1], ['> literal', 0])
                self.assertEqual(result[2], ['a\ncontinued\nb', 1])
                self.assertEqual(result[3], ['a\n\nb', 1])
                self.assertEqual(result[4][1], 8)
                self.assertIn('> deep', result[4][0])
                self.assertEqual(result[5], ['• list quote', 1])
                self.assertEqual(result[6], ['nested\nlazy', 2])
                self.assertEqual(result[7], ['codeoutside', 2])
                self.assertEqual(self.errors, [])
                page.context.close()

    def test_deep_quote_stays_within_mobile_and_desktop(self):
        self.say('> ' * 8 + '가나다라' * 60)
        for engine, browser in self.engines:
            for width in (320, 1280):
                with self.subTest(engine=engine, width=width):
                    page = self.screen(browser, width)
                    bubble = page.locator('.bubble', has_text='가나다라').last
                    self.assertEqual(bubble.locator('blockquote').count(), 8)
                    self.assertTrue(bubble.evaluate("""e => { const r=e.getBoundingClientRect();
                      return document.documentElement.scrollWidth <= innerWidth && [...e.querySelectorAll('blockquote')].every(q => q.getBoundingClientRect().right <= r.right + 1); }"""))
                    self.assertEqual(self.errors, [])
                    page.context.close()

    def test_card_quote_and_theme_contrast(self):
        task = self.take('합성 질문')
        text = '> 본문 **굵게**\n> [링크](https://example.invalid/x)\n>\n> 두 번째 문단'
        self.c.contact('elm', 'question', '합성 제목', text, ref=task)
        question = next(q['id'] for q in self.c.show('H-1')['questions'] if q['ref'] == task)
        for engine, browser in self.engines:
            for width in (390, 1280):
                with self.subTest(engine=engine, width=width):
                    page = self.screen(browser, width)
                    body = page.locator(f'#ask-{question} .prose')
                    quote = body.locator('blockquote.md-quote')
                    self.assertEqual(quote.count(), 1)
                    self.assertEqual(quote.locator('strong').inner_text(), '굵게')
                    self.assertEqual(quote.locator('a').get_attribute('href'), 'https://example.invalid/x')
                    copied = body.evaluate("""e => { const s=getSelection(); s.selectAllChildren(e);
                      const event=new ClipboardEvent('copy',{clipboardData:new DataTransfer(),bubbles:true,cancelable:true});
                      e.dispatchEvent(event); const result=[event.defaultPrevented,event.clipboardData?.getData('text/plain')]; s.removeAllRanges(); return result; }""")
                    self.assertTrue(copied[0])
                    if engine == 'chromium':
                        self.assertEqual(copied[1], text)
                    self.assertTrue(quote.evaluate('(e) => e.getBoundingClientRect().right <= e.closest(".prose").getBoundingClientRect().right + 1'))
                    for colors in ({'--soft':'#faf8f4', '--text':'#1c1b18'}, {'--soft':'#222222', '--text':'#f5f5f5'}):
                        page.evaluate("colors => Object.entries(colors).forEach(([k,v]) => document.documentElement.style.setProperty(k,v))", colors)
                        contrast = quote.evaluate('''e => { const lum = s => { const [r,g,b] = s.match(/[0-9]+/g).slice(0,3).map(Number).map(x => { x/=255; return x <= .04045 ? x/12.92 : ((x+.055)/1.055)**2.4; }); return .2126*r+.7152*g+.0722*b; };
                          const a=lum(getComputedStyle(e).color), b=lum(getComputedStyle(e).backgroundColor); return (Math.max(a,b)+.05)/(Math.min(a,b)+.05); }''')
                        self.assertGreaterEqual(contrast, 4.5)
                    self.assertEqual(self.errors, [])
                    self.assertEqual([u for u in self.requests if not u.startswith((self.url, 'blob:' + self.url))], [])
                    page.context.close()
