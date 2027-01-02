"""Formulas, Mermaid diagrams and SVG in messages and cards, seen in Chromium and WebKit. Needs playwright, and is skipped without it."""

from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import re
import threading
import time
import unittest
import xml.etree.ElementTree as ET

import httpx

from test_ui import Page, sync_playwright

try:
    from PIL import Image
except ImportError:
    Image = None

F = "`" * 3


def fenced(kind, code):
    return f"{F}{kind}\n{code}\n{F}"


FLOW = "flowchart LR\n  A[요청 접수] --> B{검토?}\n  B -->|예| C[확인]\n  B -->|아니오| D((완료))"
KINDS = {
    "flowchart": FLOW,
    "graph": "graph TD\n  subgraph 묶음\n    A-->B\n  end",
    "sequence": "sequenceDiagram\n  autonumber\n  actor 사용자\n  participant 비서\n  사용자->>비서: 요청<br>두 줄\n  Note over 사용자,비서: 메모\n  loop 매번\n    비서-->>사용자: 답\n  end",
    "class": "classDiagram\n  class Animal {\n    +String name\n    +eat() void\n  }\n  Animal <|-- Dog",
    "state": "stateDiagram-v2\n  [*] --> 대기\n  대기 --> 진행: 시작\n  진행 --> [*]",
    "er": "erDiagram\n  CUSTOMER ||--o{ ORDER : places\n  CUSTOMER {\n    string name\n  }",
    "pie": 'pie title 비율\n  "가" : 386\n  "나" : 85',
    "gantt": "gantt\n  dateFormat YYYY-MM-DD\n  section 준비\n  설계 :a1, 2026-01-01, 10d\n  구현 :after a1, 20d",
    "mindmap": "mindmap\n  root((생각))\n    하나\n      둘\n    셋",
    "timeline": "timeline\n  title 기록\n  2002 : 하나\n  2004 : 둘 : 셋",
    "git": "gitGraph\n  commit\n  branch dev\n  commit\n  checkout main\n  merge dev",
    "quadrant": "quadrantChart\n  x-axis 낮음 --> 높음\n  y-axis 나쁨 --> 좋음\n  A: [0.3, 0.6]",
    "xy": "xychart-beta\n  x-axis [a, b]\n  bar [1, 2]",
}
SVG = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 80"><defs><marker id="a" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto"><path d="M0 0 10 5 0 10z"/></marker>'
       '<linearGradient id="g"><stop offset="0" stop-color="#e8effe"/><stop offset="1" stop-color="#1d4ed8"/></linearGradient></defs><style>.t{font-size:14px}</style>'
       '<rect x="5" y="20" width="70" height="40" rx="6" style="fill:url(#g);stroke:#1d4ed8"/><line x1="75" y1="40" x2="130" y2="40" stroke="#333" marker-end="url(#a)"/>'
       '<circle id="c" cx="160" cy="40" r="24" fill="#e4f6ea"/><use href="#c" opacity="0.3"/><text class="t" x="40" y="45" text-anchor="middle">입력 \\ &amp; style=1</text></svg>')
MATHS = ("에너지는 $E = mc^2$이고 \\(x = \\frac{-b \\pm \\sqrt{b^2-4ac}}{2a}\\)입니다.\n\n$$\n\\sum_{i=1}^{n} i = \\frac{n(n+1)}{2}\n$$\n\n"
         "\\[\n\\begin{aligned} a &= b_1 + c \\\\ &= d \\end{aligned}\n\\]\n\n- 목록 안 $\\alpha_1 * \\beta_2$\n\n|식|값|\n|-|-|\n|$x^2$|$\\mathbb{R}$|\n\n$$ \\color{red}{a} \\quad \\overbrace{b+c}^{d} \\quad \\cancel{e} $$")
# Nothing of these is a picture: each stays as the text it is.
EVIL_SVG = {
    "script": '<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
    "script of another namespace": '<svg xmlns="http://www.w3.org/2000/svg"><h:script xmlns:h="http://www.w3.org/1999/xhtml">alert(1)</h:script></svg>',
    "onload": '<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"><rect/></svg>',
    "onclick": '<svg xmlns="http://www.w3.org/2000/svg"><rect ONCLICK="alert(1)"/></svg>',
    "foreignObject": '<svg xmlns="http://www.w3.org/2000/svg"><foreignObject><body xmlns="http://www.w3.org/1999/xhtml">x</body></foreignObject></svg>',
    "image": '<svg xmlns="http://www.w3.org/2000/svg"><image href="http://OUT/a.png"/></svg>',
    "link": '<svg xmlns="http://www.w3.org/2000/svg"><a href="javascript:alert(1)"><rect/></a></svg>',
    "use from elsewhere": '<svg xmlns="http://www.w3.org/2000/svg"><use href="http://OUT/a.svg#x"/></svg>',
    "xlink from elsewhere": '<svg xmlns="http://www.w3.org/2000/svg" xmlns:x="http://www.w3.org/1999/xlink"><use x:href="//OUT/a.svg#x"/></svg>',
    "use of data": '<svg xmlns="http://www.w3.org/2000/svg"><use href="data:image/svg+xml,%3Csvg/%3E#x"/></svg>',
    "paint from elsewhere": '<svg xmlns="http://www.w3.org/2000/svg"><rect fill="url(http://OUT/a.svg#x)"/></svg>',
    "quoted address": '<svg xmlns="http://www.w3.org/2000/svg"><rect fill=\'url("//OUT/a.svg#x")\'/></svg>',
    "style address": '<svg xmlns="http://www.w3.org/2000/svg"><rect style="fill:url(http://OUT/a)"/></svg>',
    "spaced style": '<svg xmlns="http://www.w3.org/2000/svg"><rect\n style\t=\n"background:url(http://OUT/a)"/></svg>',
    "escaped address": '<svg xmlns="http://www.w3.org/2000/svg"><rect style="fill:u\\72l(http://OUT/a)"/></svg>',
    "character reference": '<svg xmlns="http://www.w3.org/2000/svg"><rect fill="&#117;rl(http://OUT/a)"/></svg>',
    "image-set": '<svg xmlns="http://www.w3.org/2000/svg"><style>rect{fill:image-set("http://OUT/a" 1x)}</style></svg>',
    "import": '<svg xmlns="http://www.w3.org/2000/svg"><style>@import "http://OUT/a.css";</style></svg>',
    "font-face": '<svg xmlns="http://www.w3.org/2000/svg"><style>@font-face{font-family:a;src:url(http://OUT/a)}</style></svg>',
    "cdata import": '<svg xmlns="http://www.w3.org/2000/svg"><style><![CDATA[@import "//OUT/a.css";]]></style></svg>',
    "doctype": '<!DOCTYPE svg SYSTEM "http://OUT/a.dtd"><svg xmlns="http://www.w3.org/2000/svg"/>',
    "entities": '<!DOCTYPE s [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;">]><svg xmlns="http://www.w3.org/2000/svg"><text>&b;&b;&b;</text></svg>',
    "stylesheet instruction": '<?xml-stylesheet href="http://OUT/a.css"?><svg xmlns="http://www.w3.org/2000/svg"/>',
    "animation": '<svg xmlns="http://www.w3.org/2000/svg"><rect><animate attributeName="href" to="javascript:alert(1)"/></rect></svg>',
    "set": '<svg xmlns="http://www.w3.org/2000/svg"><set attributeName="onload" to="alert(1)"/></svg>',
    "iframe": '<svg xmlns="http://www.w3.org/2000/svg"><iframe src="http://OUT/"/></svg>',
    "base": '<svg xmlns="http://www.w3.org/2000/svg" xml:base="http://OUT/"><rect/></svg>',
    "used over and over": '<svg xmlns="http://www.w3.org/2000/svg"><g id="a"><rect/><rect/></g><g id="b"><use href="#a"/><use href="#a"/></g><use href="#b"/></svg>',
    "uses itself": '<svg xmlns="http://www.w3.org/2000/svg"><g id="a"><use href="#a"/></g></svg>',
    "too many uses": '<svg xmlns="http://www.w3.org/2000/svg"><rect id="a"/>' + '<use href="#a"/>' * 51 + "</svg>",
    "marker within marker": '<svg xmlns="http://www.w3.org/2000/svg"><marker id="a"><path marker-mid="url(#a)" d="M0 0 1 1 2 2"/></marker></svg>',
    "marker by style": '<svg xmlns="http://www.w3.org/2000/svg"><style>path{marker-mid:url(#a)}</style></svg>',
    "pattern": '<svg xmlns="http://www.w3.org/2000/svg"><pattern id="a" width="0.001" height="0.001"><rect/></pattern></svg>',
    "too many parts": '<svg xmlns="http://www.w3.org/2000/svg">' + "<g/>" * 2001 + "</svg>",
    "too deep": '<svg xmlns="http://www.w3.org/2000/svg">' + "<g>" * 70 + "</g>" * 70 + "</svg>",
    "too long": '<svg xmlns="http://www.w3.org/2000/svg"><desc>' + "a" * 50_000 + "</desc></svg>",
    "hidden name": '<svg xmlns="http://www.w3.org/2000/svg"><rect data-gs="fill:url(http://OUT/a)"/></svg>',
    "not an svg": "<html><body>x</body></html>",
    "broken": '<svg xmlns="http://www.w3.org/2000/svg"><rect></svg>',
}


@unittest.skipUnless(sync_playwright, "playwright is not installed")
class Rich(Page):
    def setUp(self):
        super().setUp()
        self.c.say("H-1", "처음")
        webkit = self.play.webkit.launch()
        self.addCleanup(webkit.close)
        self.engines = [("chromium", self.browser), ("webkit", webkit)]
        self.outside = outside = []

        class Elsewhere(BaseHTTPRequestHandler):  # another origin: nothing may ever ask it anything
            def log_message(self, *args):
                pass

            def do_GET(self):
                outside.append(self.path)
                self.send_response(204)
                self.end_headers()

        class Listener(ThreadingHTTPServer):
            def get_request(self):
                pair = super().get_request()
                outside.append("TCP")
                return pair

        server = Listener(("127.0.0.1", 0), Elsewhere)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.out = "127.0.0.1:%d" % server.server_port

    def say(self, text, who="elm"):
        with closing(self.s._connect()) as db:
            now = int(time.time())
            ident = db.execute("INSERT INTO messages(chat,sender,text,at,handled_at,how) VALUES(1,?,?,?,?,'noted')", (who, text, now, now)).lastrowid
            db.commit()
        return ident

    def screen(self, browser, width=1280, height=900, where="#chat/H-1", held=None, clock=False):
        """held: a list that gets the requests for the frame, to be let go by the test."""
        context = browser.new_context(viewport={"width": width, "height": height}, has_touch=width < 500, is_mobile=width < 500)
        self.addCleanup(context.close)
        if held is not None:
            context.route(re.compile(r"/diagram\?"), held.append)
        if clock:
            context.add_init_script("""window.testGaps = []; let lastTick = performance.now();
              setInterval(() => { const now = performance.now(); testGaps.push(now - lastTick); lastTick = now; }, 20);""")
        page = context.new_page()
        page.set_default_timeout(15000)
        self.asked, self.wrong = [], []
        page.on("request", lambda r: self.asked.append(r.url))
        page.on("pageerror", lambda e: self.wrong.append(str(e)))
        page.on("console", lambda m: m.type in ("error", "warning") and self.wrong.append(m.text))
        page.on("dialog", lambda d: (self.wrong.append("dialog"), d.dismiss()))
        page.goto(self.url + where)
        page.locator(".bubble, .prose").first.wait_for()
        return page

    def when(self, page, script):
        """The page's policy forbids eval, so Playwright cannot wait inside it: it is asked again and again."""
        for _ in range(600):
            if page.evaluate(script):
                return
            page.wait_for_timeout(50)
        self.fail(script)

    def request_drawings(self, page):
        page.evaluate("""() => document.querySelectorAll('.md-figure[data-state=idle] .md-view').forEach(b => b.click())""")

    def settled(self, page):
        self.when(page, "() => !document.querySelector('.md-figure[data-state=wait]')")
        self.when(page, "() => [...document.querySelectorAll('.md-image img')].every((i) => i.complete && i.naturalWidth > 0)")

    def nothing_left_the_page(self):
        self.assertEqual([u for u in self.asked if not u.startswith((self.url, "blob:" + self.url))], [])
        self.assertEqual(self.outside, [])

    def fits(self, page):
        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth && [...document.querySelectorAll('.scroll')].every((e) => e.scrollWidth <= e.clientWidth)"))
        self.assertEqual(page.evaluate("""[...document.querySelectorAll('.bubble, .prose')].filter((b) => { const r = b.getBoundingClientRect();
            return r.width && (r.right > innerWidth + 1 || [...b.querySelectorAll('.md-figure, .md-wide, .tex')].some((x) => x.getBoundingClientRect().right > r.right + 1)); }).map((b) => b.textContent.slice(0, 60))"""), [])

    def test_visible_small_diagram_is_automatic_and_code_remains_inert(self):
        simple = "flowchart LR\n A[Start] --> B[End]"
        source = 'const value = "<img src=x onerror=alert(1)>"; // hello'
        self.say(fenced("javascript", source) + "\n\n" + fenced("unknown", source))
        self.say(fenced("mermaid", simple))
        for engine, browser in self.engines:
            for width in (390, 1280):
                with self.subTest(engine=engine, width=width):
                    page = self.screen(browser, width)
                    page.locator('.md-figure[data-state=done] img').wait_for()
                    figure = page.locator('.md-figure').last
                    button = figure.get_by_role('button', name='원문 보기')
                    box = button.bounding_box()
                    page.mouse.click(box['x'] + box['width'] / 2, box['y'] + box['height'] / 2)
                    self.assertEqual(figure.locator('pre code').inner_text(), simple)
                    blocks = page.locator('.md-fence:not(.md-figure)')
                    self.assertEqual(blocks.first.locator('code').inner_text(), source)
                    self.assertGreater(blocks.first.locator('.code-keyword').count(), 0)
                    self.assertEqual(blocks.last.locator('code span').count(), 0)
                    self.assertEqual(blocks.locator('img').count(), 0)
                    self.assertEqual(self.wrong, [])
                    self.nothing_left_the_page()
                    page.context.close()

    def test_scrolled_into_view_diagram_is_automatically_drawn(self):
        simple = "flowchart LR\n A[Start] --> B[End]"
        self.say(fenced("mermaid", simple))
        for n in range(30):
            self.say(f"뒤에 온 말 {n}")
        for engine, browser in self.engines:
            for width in (390, 1280):
                with self.subTest(engine=engine, width=width):
                    page = self.screen(browser, width, 700)
                    page.locator('.scroll').last.evaluate('(s) => { s.scrollTop = s.scrollHeight; }')
                    page.evaluate('draw(true)')
                    figure = page.locator('.md-figure').first
                    page.wait_for_timeout(700)
                    self.assertEqual(figure.get_attribute('data-state'), 'idle')
                    self.assertTrue(page.evaluate("""() => { const el = document.querySelector('.md-figure'); draw(); return el.isConnected && richAutoWatch?.targets.has(el); }"""))
                    before = page.evaluate('richAsked')
                    figure.evaluate("e => e.scrollIntoView({block: 'center'})")
                    figure.locator('img').wait_for(timeout=3000)
                    self.assertEqual(page.evaluate('richAsked'), before + 1)
                    self.assertEqual(self.wrong, [])
                    self.nothing_left_the_page()
                    page.context.close()

    def test_observation_is_bounded_and_released_on_redraw_and_removal(self):
        for n in range(12):
            self.say("\n\n".join(fenced("mermaid", f"flowchart LR\n A{n}_{i} --> B{n}_{i}") for i in range(6)))
        for n in range(20):
            self.say(f"뒤에 온 말 {n}")
        for engine, browser in self.engines:
            with self.subTest(engine=engine):
                page = self.screen(browser, 390, 700)
                page.locator('.scroll').last.evaluate('(s) => { s.scrollTop = s.scrollHeight; }')
                observed = page.evaluate("""async () => {
                  draw(true); draw(true); await Promise.resolve();
                  return [richAutoWatch?.targets.size || 0,
                    [...(richAutoWatch?.targets.keys() || [])].filter(e => !e.isConnected).length];
                }""")
                self.assertEqual(observed, [64, 0])
                page.evaluate("document.querySelectorAll('.md-figure').forEach(e => e.remove())")
                self.when(page, '() => richAutoWatch === null')
                fallback = page.evaluate("""async () => {
                  window.IntersectionObserver = undefined;
                  for (let i = 0; i < 100; i++) richWatchAuto({autoDiagrams: 2}, document.createElement('div'), () => {});
                  const pending = richAutoPending.size;
                  richAutoPending.clear();
                  for (let i = 0; i < 64; i++) richWatchAuto({autoDiagrams: 2}, document.body.appendChild(document.createElement('i')), () => {});
                  await Promise.resolve(); return [pending, richAutoFallback];
                }""")
                self.assertEqual(fallback, [64, 64])
                self.when(page, '() => richAutoFallback === 0')
                self.assertEqual(self.wrong, [])
                self.nothing_left_the_page()
                page.context.close()

    def test_automatic_budget_releases_remaining_visible_targets(self):
        self.say("\n\n".join(fenced("mermaid", f"flowchart LR\n A{i} --> B{i}") for i in range(3)))
        for engine, browser in self.engines:
            with self.subTest(engine=engine):
                page = self.screen(browser, 1280, 1500)
                self.when(page, "() => richAsked === 2 && [...richPictures.values()].every(x => x.state !== 'wait')")
                self.assertEqual(page.locator('.md-figure[data-state=done]').count(), 2)
                self.assertEqual(page.locator('.md-figure[data-state=idle]').count(), 1)
                self.assertTrue(page.evaluate('richAutoWatch === null'))
                self.nothing_left_the_page()
                page.context.close()

    def test_inherited_language_names_remain_plain_and_safe(self):
        code = 'const value = "<img src=x onerror=alert(1)>";'
        names = ('__proto__', 'constructor', 'toString', 'hasOwnProperty')
        self.say("\n\n".join(fenced(name, code) for name in names) + "\n\n끝")
        for engine, browser in self.engines:
            for width in (390, 1280):
                with self.subTest(engine=engine, width=width):
                    page = self.screen(browser, width)
                    blocks = page.locator('.md-fence')
                    self.assertEqual(blocks.count(), len(names))
                    self.assertEqual(blocks.locator('code span').count(), 0)
                    self.assertEqual(blocks.locator('img').count(), 0)
                    self.assertEqual(blocks.locator('code').all_text_contents(), [code] * len(names))
                    self.assertEqual(self.wrong, [])
                    self.nothing_left_the_page()
                    page.context.close()

    def test_automatic_frame_failure_keeps_source(self):
        simple = "flowchart LR\n A --> B"
        self.say(fenced("mermaid", simple))
        for engine, browser in self.engines:
            with self.subTest(engine=engine):
                held = []
                page = self.screen(browser, 390, held=held)
                page.evaluate('RICH.load = 300')
                self.until(1, lambda: (page.wait_for_timeout(10), len(held))[1])
                page.locator('.md-figure[data-state=no]').wait_for()
                self.assertTrue(page.locator('.md-source').is_visible())
                self.assertEqual(page.locator('.md-source code').inner_text(), simple)
                self.assertEqual(page.locator('iframe').count(), 0)
                self.nothing_left_the_page()
                page.context.close()

    def test_redraw_does_not_duplicate_automatic_request(self):
        self.say(fenced("mermaid", "flowchart LR\n A --> B"))
        for engine, browser in self.engines:
            with self.subTest(engine=engine):
                held = []
                page = self.screen(browser, 390, held=held)
                page.evaluate("draw(true); draw(true)")
                self.until(1, lambda: (page.wait_for_timeout(10), len(held))[1])
                held[0].continue_()
                page.locator('.md-figure[data-state=done]').wait_for()
                page.wait_for_timeout(300)
                self.assertEqual(page.evaluate('richAsked'), 1)
                self.assertEqual(sum('/diagram?' in u for u in self.asked), 1)
                self.nothing_left_the_page()
                page.context.close()

    def test_code_contrast_copy_and_unknown_language(self):
        code = 'const n = 42; // note\nconst s = "<img src=x onerror=alert(1)>"'
        self.say(fenced("javascript", code) + "\n\n" + fenced("mystery", code))
        for engine, browser in self.engines:
            for width in (390, 1280):
                with self.subTest(engine=engine, width=width):
                    page = self.screen(browser, width)
                    block = page.locator('.md-fence').first
                    page.evaluate("Object.defineProperty(navigator, 'clipboard', {value:{writeText: async text => {window.copied = text}}})")
                    button = block.get_by_role('button', name='코드 복사')
                    if engine == "webkit":
                        button.focus()
                        page.keyboard.press("Enter")
                    else:
                        button.click()
                    self.until(code, lambda: page.evaluate('window.copied'))
                    self.assertEqual(page.locator('.md-fence').last.locator('code span').count(), 0)
                    ratios = block.evaluate("""el => {
                      const rgb = c => c.match(/[0-9]+/g).slice(0,3).map(Number).map(x => { x /= 255; return x <= .04045 ? x / 12.92 : ((x + .055) / 1.055) ** 2.4; });
                      const lum = c => { const [r,g,b] = rgb(c); return .2126*r + .7152*g + .0722*b; };
                      const bg = lum(getComputedStyle(el.querySelector('.md-code')).backgroundColor);
                      return [...el.querySelectorAll('code, code span')].map(x => { const fg = lum(getComputedStyle(x).color); return (Math.max(bg,fg)+.05)/(Math.min(bg,fg)+.05); });
                    }""")
                    self.assertGreaterEqual(min(ratios), 4.5)
                    self.assertEqual(page.locator('.md-fence img').count(), 0)
                    self.assertEqual(self.wrong, [])
                    self.nothing_left_the_page()
                    page.context.close()

    def test_two_visible_automatic_diagrams_do_not_starve_the_event_loop(self):
        self.say("\n\n".join(fenced("mermaid", f"flowchart LR\n A{i} --> B{i}") for i in range(2)))
        for engine, browser in self.engines:
            for width in (390, 1280):
                with self.subTest(engine=engine, width=width):
                    page = self.screen(browser, width, 1200, clock=True)
                    self.when(page, "() => richAsked === 2 && [...richPictures.values()].every(x => x.state !== 'wait')")
                    page.wait_for_timeout(100)
                    self.assertEqual(page.locator('.md-figure[data-state=done]').count(), 2)
                    gap = page.evaluate('Math.max(...testGaps)')
                    print(f"\n{engine} width={width} maximum timer gap {gap:.0f} ms", flush=True)
                    self.assertLess(gap, 2000)
                    self.nothing_left_the_page()
                    page.context.close()

    def test_auto_limits_and_responsiveness(self):
        simple = "flowchart LR\n A --> B"
        self.say("\n\n".join(fenced("mermaid", simple + f"{n}") for n in range(8)))
        self.say(fenced("mermaid", "gantt\n excludes weekends\n task : 2026-01-01, 3000d"))
        for n in range(30):
            self.say(f"뒤에 온 말 {n}")
        for engine, browser in self.engines:
            with self.subTest(engine=engine):
                page = self.screen(browser, 390, 700)
                page.wait_for_timeout(2000)
                self.assertLessEqual(page.evaluate('richAsked'), 2)
                self.assertTrue(page.evaluate("""() => [...document.querySelectorAll('.md-figure[data-state=idle]')].some(e => {
                    const r = e.getBoundingClientRect(); return r.bottom < 0 || r.top > innerHeight;
                })"""), 'off-screen diagrams remain source')
                self.assertEqual(page.locator('.md-figure').last.get_attribute('data-state'), 'no')
                self.assertFalse(page.evaluate("richAutoEligible('flowchart LR\\n A ----> B')"))
                self.assertFalse(page.evaluate("richAutoEligible('gantt\\n excludes weekends')"))
                delay = page.evaluate("async () => { const t = performance.now(); await new Promise(r => setTimeout(r, 0)); return performance.now()-t; }")
                self.assertLess(delay, 1000)
                self.nothing_left_the_page()
                page.context.close()

    def test_only_the_requested_diagram_runs_and_survives_redraw(self):
        for _ in range(30):
            self.say(fenced("mermaid", FLOW))
        for engine, browser in self.engines:
            with self.subTest(engine=engine):
                page = self.screen(browser, 390)
                page.wait_for_timeout(250)
                self.assertEqual(page.locator(".md-figure[data-state=idle]").count(), 30)
                self.assertEqual(page.locator("iframe, .md-image img").count(), 0)
                self.assertFalse(any("/diagram" in u for u in self.asked))
                figure = page.locator(".md-figure").last
                self.assertEqual(figure.locator("pre code").inner_text(), FLOW)
                figure.get_by_role("button", name="그림 보기").tap()
                self.settled(page)
                url = figure.locator("img").get_attribute("src")
                page.evaluate("draw(true)")
                self.settled(page)
                self.assertEqual(page.locator(".md-image img").count(), 1)
                self.assertEqual(figure.locator("img").get_attribute("src"), url)
                self.assertEqual(page.evaluate("richAsked"), 1)
                figure.locator("img").evaluate("img => img.dispatchEvent(new Event('error'))")
                self.assertTrue(figure.locator("pre code").is_visible())
                self.assertEqual(sum("/diagram" in u for u in self.asked), 1)
                self.nothing_left_the_page()

    def test_costly_inputs_stay_text_before_the_frame_or_image(self):
        diagrams = ["timeline\n  2000 : " + "x " * n for n in (200, 740, 1480)]
        diagrams += ["flowchart LR\n  A --> B\n  " + tail for tail in (
            "linkStyle 0 stroke-dasharray:0.0001", "classDef x filter:blur(9px)", "style A animation:dash 1s",
            "%%{init: {}}%%", "A@{ shape: rect }", "A & B --> C & D", "A" + "-->A" * 70)]
        shapes = '<rect width="100" height="100" fill="blue"/>' * 900
        stages = '<feGaussianBlur stdDeviation="10"/>' * 900
        repeat = '<use href="#x"/>' * 50
        tiny = 'stroke-dasharray=".001 .001" stroke="red" stroke-linecap="round"'
        pictures = [
            f'<g {tiny}><path d="M0 0 {"C800 400 0 400 800 0 " * 180}"/></g>',
            f'<path {tiny} d="M0 0 L800 400"/>',
            '<path pathLength="9999999" stroke-dasharray="2" d="M0 0 L20 20"/>',
            '<path stroke-dasharray="2" d="M0 0 L1e9 0"/>',
            '<rect width="20" height="20" transform="scale(1000000)"/>',
            '<style>@keyframes a{to{opacity:0}}</style>',
            '<rect style="animation:a 1s infinite"/>',
            '<g id="x">' + shapes + '</g>' + repeat,
            '<g id="x"><rect/></g><use href="#x"/>',
            '<marker id="m"><rect/></marker><g id="x">' + '<path marker-mid="url(#m)" d="M0 1 L1 2 3 4"/>' * 900 + '</g>' + repeat,
            '<marker id="m"><path d="M0 0 L1 1"/></marker><path marker-mid="url(#m)" d="M0 0 L1 1"/>',
            '<filter id="a">' + stages + '</filter>',
            '<filter><feOffset/></filter>' * 900,
            '<mask id="m"><rect/></mask><rect mask="url(#m)"/>',
            '<clipPath id="m">' + '<rect/>' * 25 + '</clipPath><rect clip-path="url(#m)"/>',
        ]
        pictures = ['<svg width="800" height="400">' + body + '</svg>' for body in pictures]
        repeated = '<svg><path id="x" d="M0 0 ' + 'L1000 1000 ' * 6 + '"/>' + '<use href="#x"/>' * 6 + '</svg>'
        simple = '<svg width="160" height="60"><clipPath id="c"><rect width="120" height="50"/></clipPath><path clip-path="url(#c)" d="M0 20 L150 20" stroke="blue" stroke-width="4" stroke-dasharray="5 3"/></svg>'
        for i in range(12):
            self.say(fenced("mermaid", diagrams[1] + str(i)))
        self.say(fenced("svg", simple))
        for engine, browser in self.engines:
            with self.subTest(engine=engine):
                page = self.screen(browser, 390)
                self.settled(page)
                self.assertEqual(page.locator(".md-figure[data-state=no]").count(), 12)
                self.assertEqual(page.locator(".md-image img").count(), 1)
                self.assertEqual(page.evaluate("xs => xs.filter(x => !richRefused(x))", diagrams), [])
                self.assertEqual(page.evaluate("xs => xs.flatMap((x,i) => richPicture(x) || richPicture(x,true) ? [i] : [])", pictures), [])
                self.assertIsNone(page.evaluate("s => richPicture(s)", repeated))
                self.assertFalse(any("/diagram" in u for u in self.asked))
                self.nothing_left_the_page()

    def test_capped_dashes_and_bounded_svg_compatibility(self):
        path = '<path class="a" stroke="black" stroke-dasharray="2 2" d="M0 5 L80 5"/>'
        blocked = [
            '<svg stroke-linecap="round">' + path + '</svg>',
            '<svg><g style="stroke-linecap: SQUARE">' + path + '</g></svg>',
            '<svg><style>.a {stroke-linecap:r&#111;und}</style>' + path + '</svg>',
            '<svg>' + path + '<line stroke-linecap="square"/></svg>',
            '<svg>' + path.replace('class="a"', 'stroke-linecap="round"') + '</svg>',
        ]
        accepted = [
            '<svg role="img" preserveAspectRatio="xMidYMid meet" viewBox="0 0 100 25" font-family="Arial, sans-serif">'
            '<g transform="translate(2.5, -1)" stroke-linecap="butt">' + path + '<text y="20">test</text></g></svg>',
            '<svg><text style="font-family:system-ui" transform="translate(4)">ok</text><line stroke-linecap="round"/></svg>',
        ]
        for svg in blocked + accepted:
            self.say(fenced("svg", svg))
        invalid = ['<svg><g transform="translate(' + v + ')"/></svg>' for v in
                   ("2049", "1e9", "0) scale(2", "1,2,3", "1,,2", "1-2", "1.2.3")]
        invalid += ['<svg><g><g transform="translate(1)"/></g></svg>',
                    '<svg role="button"/>', '<svg preserveAspectRatio="xMidYMid slice"/>',
                    '<svg font-family="url(http://example.invalid/font)"/>',
                    '<svg><path d="M0 0 ' + 'L2000 2000 ' * 12 + '" transform="translate(1)"/></svg>']
        for engine, browser in self.engines:
            with self.subTest(engine=engine):
                page = self.screen(browser, 390)
                self.settled(page)
                self.assertEqual(page.locator(".md-figure[data-state=no] pre code").all_inner_texts(), blocked)
                self.assertEqual(page.locator(".md-image img").count(), len(accepted))
                self.assertEqual(page.evaluate("xs => xs.filter(x => richPicture(x))", invalid), [])
                self.assertEqual(self.wrong, [])
                self.nothing_left_the_page()

    def test_latest_messages_get_the_screen_budget(self):
        picture = fenced("svg", '<svg width="800" height="600"><rect width="80" height="20"/></svg>')
        ids = [self.say(f"row-{i} " + "$x$ " * 12 + ("\n" + picture if i >= 26 else "")) for i in range(40)]
        pages = []
        for engine, browser in self.engines:
            with self.subTest(engine=engine):
                page = self.screen(browser, 390)
                self.settled(page)
                rows = page.locator(".message").all()[1:]
                self.assertEqual([int(row.get_attribute("data-message")) for row in rows], ids)
                self.assertEqual(page.locator("math").count(), 320)
                self.assertLessEqual(page.locator(".tex *").count(), 4000)
                self.assertIn("$x$", rows[0].inner_text())
                self.assertEqual(rows[-1].locator("math").count(), 12)
                self.assertEqual(page.locator(".md-image img").count(), 12)
                self.assertTrue(rows[-14].locator("pre code").is_visible())
                last = rows[-1]
                url = last.locator("img").get_attribute("src")
                last.locator(".md-view").tap()
                history = page.evaluate("history.state")
                page.evaluate("draw(true)")
                self.assertEqual(page.evaluate("history.state"), history)
                self.assertTrue(last.locator("pre code").is_visible())
                self.assertEqual(last.locator("img").get_attribute("src"), url)
                self.nothing_left_the_page()
                page.evaluate("location.hash = '#chats'")
                page.locator("main .chat-row:visible").first.wait_for()
                held = []
                page.route("**/api/chats/*", held.append, times=1)
                with page.expect_request("**/api/chats/*"):
                    page.go_back()
                preview = page.locator(".scroll.early")
                preview.wait_for()
                self.assertEqual(preview.locator("math").count(), 320)
                self.assertEqual(preview.locator(".message").last.locator("math").count(), 12)
                self.assertEqual(preview.locator(".md-image img").count(), 12)
                self.assertEqual(preview.locator(".md-view:enabled").count(), 0)
                held[0].continue_()
                preview.wait_for(state="detached")
                self.assertEqual(last.locator("img").get_attribute("src"), url)
                self.assertTrue(last.locator("pre code").is_visible())
                self.assertEqual(self.wrong, [])
                self.nothing_left_the_page()
                pages.append((engine, page, page.evaluate("history.state"), url))
        self.say("fresh " + "$y$ " * 12 + "\n" + picture)
        for engine, page, history, url in pages:
            with self.subTest(engine=engine):
                page.evaluate("refresh()")
                fresh = page.locator(".message", has_text="fresh")
                fresh.locator("img").wait_for()
                self.settled(page)
                self.assertEqual(fresh.locator("math").count(), 12)
                self.assertEqual(page.locator("math").count(), 320)
                self.assertEqual(page.locator(".md-image img").count(), 12)
                older = page.locator(f'.message[data-message="{ids[-1]}"]')
                self.assertTrue(older.locator("pre code").is_visible())
                self.assertEqual(older.locator("img").get_attribute("src"), url)
                self.assertEqual(page.evaluate("history.state"), history)

    def test_elements_and_geometry_run_out_before_formula_and_pixel_counts(self):
        picture = fenced("svg", '<svg width="80" height="50"><path d="M0 0 ' + 'L1000 1000 ' * 10 + '"/></svg>')
        for i in range(40):
            self.say(f"row-{i} " + r"$\frac{x^2+y^2}{a^2+b^2}$ " * 12 + ("\n" + picture if i >= 26 else ""))
        for engine, browser in self.engines:
            with self.subTest(engine=engine):
                page = self.screen(browser, 390)
                self.settled(page)
                rows = page.locator(".message")
                self.assertEqual(rows.last.locator("math").count(), 12)
                self.assertEqual(rows.last.locator("img").count(), 1)
                self.assertIn(r"$\frac", rows.nth(1).inner_text())
                self.assertTrue(rows.nth(-14).locator("pre code").is_visible())
                self.assertLess(page.locator("math").count(), 320)
                self.assertLessEqual(page.locator(".tex *").count(), 4000)
                self.assertLess(page.locator(".md-image img").count(), 14)
                self.assertEqual(self.wrong, [])
                self.nothing_left_the_page()

    def test_gantt_has_no_clock_dependent_marker(self):
        source = "%% sample\n" + KINDS["gantt"]
        self.say(fenced("mermaid", source))
        for engine, browser in self.engines:
            for day in ("2026-01-05", "2026-12-30", "2027-06-01"):
                with self.subTest(engine=engine, day=day):
                    page = self.screen(browser)
                    page.clock.set_fixed_time(day + "T10:00:00Z")
                    page.evaluate("""() => addEventListener("message", e => {
                        if (e.data?.svg) window.output = e.data.svg;
                    })""")
                    self.assertTrue(page.evaluate("s => !!richRefused(s)", source + "\ntodayMarker stroke:red"))
                    self.request_drawings(page)
                    self.settled(page)
                    self.assertEqual(page.locator(".md-image img").count(), 1)
                    self.assertEqual(page.frames[-1].evaluate("new Date().toISOString().slice(0,10)"), day)
                    svg = ET.fromstring(page.evaluate("window.output"))
                    self.assertFalse(svg.findall(".//*[@class='today']"))
                    self.assertEqual(sum("task" in el.get("class", "").split() for el in svg.findall(".//{*}rect")), 2)
                    self.assertEqual(page.locator("pre code").text_content(), source)
                    self.assertEqual(self.wrong, [])
                    self.nothing_left_the_page()
                    page.close()

    def test_formula_budget_and_paint_boundary(self):
        bad = [r"\rule{999em}{999em}", r"\rule[-12em]{10em}{4em}", r"\rule[10em]{8em}{3em}", r"a\hspace{-20em}b", r"a\!b", r"a\kern-90em b", r"\hspace{-90em}b", r"\sqrt{" * 16 + "x" + "}" * 16]
        for _ in range(30):
            self.say(r"$\frac{a}{b}$ " * 150)
        self.say("앞 메시지")
        self.say(" ".join("$" + x + "$" for x in bad) + " $x^2$")
        self.say("뒤 메시지")
        for engine, browser in self.engines:
            with self.subTest(engine=engine):
                page = self.screen(browser, 344)
                page.evaluate("draw(true)")
                self.assertLessEqual(page.locator("math").count(), 320)
                self.assertLessEqual(page.locator(".tex *").count(), 4000)
                box = page.locator(".bubble", has_text=bad[0])
                self.assertEqual(box.locator("math").count(), 1)
                self.assertTrue(box.evaluate("""b => {
                    const t = b.querySelector('.tex'), r = t.getBoundingClientRect(), outer = b.getBoundingClientRect();
                    return getComputedStyle(t).contain.includes('paint') && r.top >= outer.top && r.bottom <= outer.bottom;
                }"""))
                self.fits(page)

    def test_tcp_listener_and_synthetic_resource_hints(self):
        import socket
        with socket.create_connection(("127.0.0.1", int(self.out.split(":")[1])), timeout=2):
            self.until(["TCP"], lambda: self.outside)
        self.outside.clear()
        # Synthetic coverage, including hints which need never send HTTP.
        probes = [f'<link rel="{rel}" href="{scheme}{self.out}/{i}">' for i in range(43)
                  for rel in ("preconnect", "prefetch", "dns-prefetch", "preload") for scheme in ("http://", "//", "https://")]
        self.assertEqual(len(probes), 516)
        for engine, browser in self.engines:
            with self.subTest(engine=engine):
                page = self.screen(browser)
                self.assertEqual(page.evaluate("""async xs => {
                    for (const x of xs) {
                        if (await richDiagram('flowchart LR\\n A["' + x + '"]') || richPicture('<svg>' + x + '</link></svg>')) return x;
                    }
                    return document.querySelectorAll('iframe').length;
                }""", probes), 0)
                page.wait_for_timeout(400)
                self.nothing_left_the_page()

    def test_formulas_diagrams_and_pictures_are_drawn_and_nothing_is_asked_of_anyone_else(self):
        for text in ("앞 글\n\n" + fenced("mermaid", FLOW) + "\n뒤 글", MATHS, fenced("svg", SVG), fenced("Mermaid", KINDS["sequence"])):
            self.say(text)
        for engine, browser in self.engines:
            for width in (1280, 390):
                with self.subTest(engine=engine, width=width):
                    page = self.screen(browser, width)
                    self.request_drawings(page)
                    self.settled(page)
                    self.assertEqual(page.evaluate("[...document.querySelectorAll('.md-figure')].map((e) => [e.dataset.state, e.dataset.note])"), [["done", ""]] * 3)
                    self.assertEqual(page.evaluate("[document.querySelectorAll('.bubble .tex').length, document.querySelectorAll('.tex.display').length, document.querySelectorAll('.tex a, .tex img').length]"), [8, 3, 0])
                    self.assertEqual(page.evaluate("[...document.querySelectorAll('.tex math')].filter((m) => { const r = m.getBoundingClientRect(); return !(r.width > 5 && r.height > 5); }).length"), 0)
                    self.fits(page)
                    self.assertEqual(self.wrong, [])  # before the screenshots: taking one, Playwright adds a style that this page's policy refuses
                    for n in range(3):  # there is something in each picture, not an empty box
                        image = page.locator(".md-image img").nth(n)
                        image.scroll_into_view_if_needed()
                        shot = Image.open(BytesIO(image.screenshot())).convert("RGB")
                        self.assertGreater(len(shot.getcolors(1_000_000)), 20)
                    self.assertEqual(page.locator(".md-image img").first.get_attribute("alt"), "Mermaid 다이어그램: flowchart LR")
                    self.nothing_left_the_page()

    def test_every_allowed_kind_of_diagram_is_drawn(self):
        for engine, browser in self.engines:
            with self.subTest(engine=engine):
                page = self.screen(browser)
                for kind, source in KINDS.items():
                    with self.subTest(kind=kind):
                        self.assertEqual(page.evaluate("async (s) => { const p = richRefused(s) || await richDiagram(s); return p && p.url ? [p.width > 50, p.height > 30] : p; }", source), [True, True])
                self.assertEqual(self.wrong, [])
                self.nothing_left_the_page()

    def test_what_only_looks_like_mathematics_stays_as_written(self):
        self.say("x")
        same = ["값은 $5 and $10 사이", "$100-$200", "US$5, US$10", "$HOME:$PATH", "$HOME/$USER 에 둔다", "echo $(date) > $(pwd)/$(id)", "${A}-${B}", "$ x $", "kill $$ && echo $$", "가격대 $$$ 또는 $$",
                "a$b$c", "\\$x\\$ 는 그대로", "`$x$` 가 아니라", "$x\ny$", "\\(닫지 않음", "\\[참고\\]", "\\[TODO\\]", "$$\n닫지 않음", "괄호 \\( \\) 빈 것", "$\\notacommand$", "$x^{$"]
        for engine, browser in self.engines:
            with self.subTest(engine=engine):
                page = self.screen(browser)
                drawn = page.evaluate("(texts) => texts.filter((t) => bubble(t, () => {}).querySelector('.tex'))", same)
                self.assertEqual(drawn, [])
                changed = page.evaluate("(texts) => texts.map((t) => [t, bubble(t, () => {}).textContent]).filter(([a, b]) => a !== b).map(([a]) => a)", same)
                # as before this change: an escaped bracket loses its backslash, and the marks of code are not shown
                self.assertEqual(changed, ["`$x$` 가 아니라", "\\[참고\\]", "\\[TODO\\]"])
                self.assertEqual(page.evaluate("(t) => [bubble(t, () => {}).querySelectorAll('.tex').length, bubble(t, () => {}).textContent.startsWith('값은')]", "값은$x$다. ($a$) **$b$** [$c$](#chats)"), [4, True])
                self.assertEqual(self.wrong, [])

    def test_a_formula_that_asks_for_more_than_a_formula_stays_as_written(self):
        self.say("x")
        refused = ["$\\href{http://OUT/}{x}$", "$\\url{http://OUT/}$", "$\\includegraphics{http://OUT/a.png}$", "$\\htmlClass{a}{b}$", "$\\htmlStyle{color:red}{b}$", "$\\class{a}{b}$", "$\\style{color:red}{b}$",
                   "$\\data{a=1}{b}$", "$\\label{a}\\ref{a}$", "$\\def\\a{\\a\\a}\\a$", "$$\\newcommand{\\a}{\\a}\\a$$", "$" + "x" * 2001 + "$"]
        refused = [t.replace("OUT", self.out) for t in refused]
        for engine, browser in self.engines:
            with self.subTest(engine=engine):
                page = self.screen(browser)
                self.assertEqual(page.evaluate("(texts) => texts.filter((t) => { const b = bubble(t, () => {}); return b.querySelector('.tex, a, img') || b.textContent !== t; })", refused), [])
                self.assertEqual(page.evaluate("bubble('$a$ '.repeat(500), () => {}).querySelectorAll('.tex').length"), 40)
                self.assertEqual(page.evaluate("bubble('$a$', () => {}).querySelectorAll('.tex').length"), 1, "the next message has its own count")
                self.assertFalse(page.evaluate("(s) => !!bubble(s, () => {}).querySelector('math')", r"$$\rule{9999em}{9999em}$$"))
                self.assertEqual(self.wrong, [])
                self.nothing_left_the_page()

    def test_a_long_worst_message_is_still_drawn_soon(self):
        self.say("x")
        for engine, browser in self.engines:
            with self.subTest(engine=engine):
                page = self.screen(browser)
                slow = page.evaluate("""(parts) => parts.flatMap((p) => ["", "a ", "- ", "|a|b|\\n|-|-|\\n"].map((head) => {
                    const text = head + p.repeat(20000).slice(0, 19998), from = performance.now(), b = bubble(text, () => {});
                    return [head + p, Math.round(performance.now() - from), b.textContent.length > 0]; })).filter(([, ms, there]) => ms > 1500 || !there)""",
                                     ["$", "$a", "$a ", "$$", "$$a ", "\\(", "\\( a", "$$\n", "\\[\n", "\\[ x\n", "$a$ ", "\n$$x$$", "$x^2$ *"])
                self.assertEqual(slow, [])
                self.assertEqual(self.wrong, [])

    def test_an_svg_that_could_run_load_or_lead_anywhere_stays_as_written(self):
        self.say("x")
        evil = {name: text.replace("OUT", self.out) for name, text in EVIL_SVG.items()}
        for engine, browser in self.engines:
            with self.subTest(engine=engine):
                page = self.screen(browser)
                self.assertEqual(page.evaluate("(all) => Object.entries(all).filter(([, t]) => { try { return richPicture(t); } catch { return false; } }).map(([n]) => n)", evil), [])
                shown = page.evaluate("""(all) => Object.entries(all).filter(([, t]) => { const b = bubble('```svg\\n' + t + '\\n```', () => {}); main.append(b);
                    const f = b.querySelector('.md-figure'), ok = f.dataset.state === 'no' && f.dataset.note && !b.querySelector('img') && b.querySelector('pre code').textContent === t && b.querySelector('.md-view').hidden && !b.querySelector('.md-source').hidden;
                    b.remove(); return !ok; }).map(([n]) => n)""", evil)
                self.assertEqual(shown, [])
                page.wait_for_timeout(300)
                if engine == "webkit":  # for XML that cannot be read, WebKit writes its own error page, whose styling this page's policy refuses
                    self.wrong = [w for w in self.wrong if "Refused to apply a stylesheet" not in w]
                self.assertEqual(self.wrong, [])
                self.nothing_left_the_page()

    def test_an_ordinary_svg_is_shown_as_a_picture_made_of_what_was_checked(self):
        self.say("x")
        bare = '<svg viewBox="0 0 10 10"><!-- 메모 --><rect width="10" height="10"/></svg>'
        for engine, browser in self.engines:
            with self.subTest(engine=engine):
                page = self.screen(browser)
                made = page.evaluate("async (t) => { const p = richPicture(t); const i = new Image(); i.src = p.url; await i.decode(); return [p.width, p.height, i.naturalWidth, i.naturalHeight]; }", SVG)
                self.assertEqual(made, [200, 80, 200, 80])
                self.assertEqual(page.evaluate("(t) => { const p = richPicture(t); return [p.width, p.height]; }", bare), [10, 10])
                # words in the picture that look like an attribute are still the words that were written
                out = page.evaluate("async (t) => { let kept; const make = URL.createObjectURL; URL.createObjectURL = (b) => make.call(URL, (kept = b)); richPicture(t); URL.createObjectURL = make; return kept.text(); }",
                                    '<svg viewBox="0 0 90 20"><text style="fill: red">set style = 1, style=2</text></svg>')
                self.assertIn('<text style="fill: red">set style = 1, style=2</text>', out)
                self.assertIsNone(page.evaluate("(t) => richPicture(t)", bare.replace('viewBox="0 0 10 10"', 'width="90000" height="45000"')))
                self.assertEqual(self.wrong, [])

    def test_a_diagram_that_is_refused_or_fails_stays_as_written(self):
        refused = {
            "settings": "%%{init: {'securityLevel': 'loose'}}%%\n" + FLOW,
            "front matter": "---\nconfig:\n  securityLevel: loose\n---\n" + FLOW,
            "shape data": f"flowchart LR\n  A@{{ img: \"http://{self.out}/a.png\" }}",
            "formula": "flowchart LR\n  A[\"$$x$$\"]",
            "a kind with HTML in it": "journey\n  title t\n  section s\n    a: 5: me",
            "another kind": "architecture-beta\n  service a(cloud)[a]",
            "not a diagram": "그냥 글",
            "days walked one by one": "gantt\n  dateFormat YYYY-MM-DD\n  excludes weekends\n  a : 2026-01-01, 3d",
            "a long link": "flowchart LR\n  A ----> B",
            "a long thick link": "graph TD\n  A ====> B",
            "a long dotted link": "flowchart LR\n  A -...-> B",
            "too long": "flowchart LR\n  A[" + "a" * 3000 + "]",
            "too many lines": "flowchart LR\n" + "  A-->B\n" * 100,
        }
        failing = {
            "broken": "flowchart LR\n  A -->",
            "too many edges": "flowchart LR\n  " + " & ".join(f"a{i}" for i in range(15)) + " --> " + " & ".join(f"b{i}" for i in range(15)),
            "never a working day": "gantt\n  dateFormat YYYY-MM-DD\n  excludes monday,tuesday,wednesday,thursday,friday,saturday,sunday\n  a : 2026-01-01, 3d",
        }
        for text in [*refused.values(), *failing.values()]:
            self.say(fenced("mermaid", text))
        for engine, browser in self.engines:
            with self.subTest(engine=engine):
                page = self.screen(browser)
                self.request_drawings(page)
                self.settled(page)
                self.assertEqual(page.evaluate("(all) => all.filter((s) => richRefused(s))",  # and these are drawn: two steps of link, and dashes that are no link
                                               ["flowchart LR\n  A ---> B -..-> C ===> D", "%% ----- 구분 -----\nflowchart LR\n  A --> B", "sequenceDiagram\n  A->>B: ----- excludes"]), [])
                returns = "%% a\rjourney\r  title t\nflowchart LR"  # one line to JavaScript's "\n", a journey to Mermaid
                self.assertTrue(page.evaluate("(s) => richRefused(s)", returns))
                figures = page.evaluate("[...document.querySelectorAll('.md-figure')].map((e) => [e.dataset.state, e.querySelector('pre code').textContent, !!e.querySelector('img'), e.querySelector('.md-source').hidden, !!e.dataset.note])")
                self.assertEqual(figures, [["no", text, False, False, True] for text in [*refused.values(), *failing.values()]])
                self.assertEqual(self.wrong, [])
                self.nothing_left_the_page()

    def test_what_a_diagram_names_is_neither_run_fetched_nor_linked(self):
        hostile = [
            f'flowchart LR\n  A --> B\n  click A href "http://{self.out}/click" "tip"\n  click B call alert(1)',
            f'flowchart LR\n  A["<img src=http://{self.out}/img onerror=alert(1)>"] --> B["<script>alert(1)</script>"]',
            f"flowchart LR\n  A --> B\n  classDef x fill:url(http://{self.out}/fill)\n  class A x\n  style B fill:url(http://{self.out}/style)",
            f'sequenceDiagram\n  participant A\n  link A: docs @ http://{self.out}/link\n  A->>A: <a href="http://{self.out}/a">x</a>',
            f'classDiagram\n  class A\n  link A "http://{self.out}/class" "tip"',
        ]
        self.say("x")
        for engine, browser in self.engines:
            page = self.screen(browser)
            for source in hostile:
                with self.subTest(engine=engine, source=source[:60]):
                    made = page.evaluate(  # the text of the picture that would be shown
                        """async (s) => { const seen = []; const keep = URL.createObjectURL; URL.createObjectURL = (b) => { seen.push(b); return keep(b); };
                            try { const p = await richDiagram(s); return p ? await seen.at(-1).text() : null; } finally { URL.createObjectURL = keep; } }""", source)
                    if made is not None:  # drawn without what it named, or not at all
                        self.assertIsNone(re.search(r"<a[\s>]|<image|<script|<foreignObject|\shref=\"(?!#)|\son\w+=|url\(\s*[\"']?(?!#)", made))
            page.wait_for_timeout(300)
            self.assertEqual(self.wrong, [w for w in self.wrong if "Content Security Policy" in w or "Content-Security-Policy" in w], "only the frame's own refusals")
            self.nothing_left_the_page()

    def test_frame_policy_blocks_tested_requests_and_script_execution(self):
        self.say(fenced("mermaid", FLOW))
        for engine, browser in self.engines:
            with self.subTest(engine=engine):
                page = self.screen(browser)
                self.request_drawings(page)
                self.settled(page)
                self.assertEqual(page.evaluate("[...document.querySelectorAll('iframe')].map((f) => [f.getAttribute('sandbox'), f.getAttribute('aria-hidden'), f.tabIndex])"), [["allow-scripts", "true", -1]])
                frame = next(f for f in page.frames if "/diagram" in f.url)
                reach = frame.evaluate("""async ([app, out]) => { const no = (f) => { try { f(); return false; } catch { return true; } };
                    const asked = async (u) => { try { await fetch(u, { mode: 'no-cors' }); return false; } catch { return true; } };
                    const img = (u) => new Promise((done) => { const i = new Image(); i.onload = () => done(false); i.onerror = () => done(true); i.src = u; });
                    return [self.origin, no(() => document.cookie), no(() => localStorage.length), no(() => parent.document.title), await asked(app + 'api/state'), await asked('http://' + out + '/fetch'), await img('http://' + out + '/img'), window.open('http://' + out + '/open') === null]; }""", [self.url, self.out])
                self.assertEqual(reach, ["null", True, True, True, True, True, True, True])
                # Exercise specific sinks. WebKit preconnect is a known exception to CSP.
                frame.evaluate("""(out) => { const at = (p) => 'http://' + out + '/' + p; window.ran = [];
                    const holder = document.createElement('div'); document.body.append(holder);
                    holder.innerHTML = `<img src="x:" onerror="ran.push('handler')"><img src="${at('markup')}"><link rel="stylesheet" href="${at('sheet')}"><style>@import url(${at('import')}); p { background: url(${at('css')}) }</style>`
                        + `<p>.</p><video src="${at('video')}"></video><object data="${at('object')}"></object><iframe src="${at('frame')}"></iframe><svg><image href="${at('image')}"/></svg>`;
                    const script = document.createElement('script'); script.textContent = "ran.push('script')"; holder.append(script);
                    setTimeout(() => {  // outside of what the test itself evaluates, which the browser exempts
                        for (const [name, run] of [['eval', () => eval('1')], ['function', () => Function('return 1')()]]) { try { run(); ran.push(name); } catch {} }
                        try { new WebSocket('ws://' + out + '/socket'); } catch {}
                        try { navigator.sendBeacon(at('beacon'), 'x'); } catch {}
                        ran.done = true; }, 50); }""", self.out)
                for _ in range(100):
                    if frame.evaluate("window.ran.done === true"):
                        break
                    page.wait_for_timeout(50)
                page.wait_for_timeout(500)
                self.assertEqual(frame.evaluate("[window.ran.done, [...window.ran]]"), [True, []])
                self.assertEqual(self.outside, [])
                frame.evaluate("(out) => { try { top.location.href = 'http://' + out + '/top'; } catch {} location.href = 'http://' + out + '/away'; }", self.out)
                page.wait_for_timeout(800)
                self.assertEqual(self.outside, [], "not even by going there itself")
                self.assertTrue(page.url.startswith(self.url))
        page = httpx.get(self.url + "diagram", headers={"accept-encoding": "identity"})
        policy = page.headers["content-security-policy"]
        self.assertRegex(policy, r"^default-src 'none'; script-src 'sha256-[\w+/=]+' 'sha256-[\w+/=]+'; style-src 'unsafe-inline'; sandbox allow-scripts; frame-ancestors 'self'$")
        self.assertEqual(page.headers["x-content-type-options"], "nosniff")
        packed = httpx.get(self.url + "diagram", headers={"accept-encoding": "gzip"})
        self.assertEqual((packed.headers["content-encoding"], packed.headers["vary"], packed.content == page.content), ("gzip", "Accept-Encoding", True))
        self.assertLess(int(packed.headers["content-length"]), len(page.content) // 2)

    def test_the_page_lets_in_only_that_frame_and_loads_the_frame_only_when_there_is_a_diagram(self):
        self.say("$x$ 와 " + fenced("svg", SVG))
        page = self.screen(self.browser)
        self.settled(page)
        self.assertEqual([u for u in self.asked if "diagram" in u or "mermaid" in u], [])
        policy = page.request.get(self.url).headers["content-security-policy"]
        self.assertTrue(policy.endswith("; frame-src 'self'"))
        self.assertIn("default-src 'none'; style-src 'self'; script-src 'self';", policy)
        self.assertNotIn("unsafe", policy)
        self.assertNotIn("font-src", policy)

    def test_where_the_drawing_takes_too_long_or_the_frame_does_not_come_the_text_stays(self):
        self.say("x")
        for engine, browser in self.engines:
            with self.subTest(engine=engine):
                held = []
                page = self.screen(browser, held=held)
                page.evaluate("RICH.load = 300")
                self.say(fenced("mermaid", FLOW))
                page.evaluate("refresh()")
                page.locator(".md-view").first.wait_for()
                self.request_drawings(page)
                page.locator(".md-figure[data-state=no]").wait_for()
                self.assertTrue(page.locator(".md-source").is_visible())
                self.assertEqual(page.evaluate("[document.querySelectorAll('iframe').length, richPictures.size]"), [0, 0], "the next drawing offers a new request")
                page.context.unroute(re.compile(r"/diagram\?"))
                page.evaluate("RICH.load = 30000; draw(true)")
                self.assertEqual(page.locator("iframe").count(), 0)
                self.request_drawings(page)
                page.locator(".md-figure[data-state=done]").wait_for()
                page.evaluate("RICH.draw = 0; richPictures.clear(); draw(true)")
                self.request_drawings(page)
                page.locator(".md-figure[data-state=no]").wait_for()
                self.assertEqual(page.evaluate("[document.querySelectorAll('iframe').length, richPictures.size]"), [0, 1], "a frame that did not answer is thrown away, and the same text is not tried over and over")
                with closing(self.s._connect()) as db:
                    db.execute("DELETE FROM messages WHERE text LIKE '%mermaid%'")
                    db.commit()

    def test_what_is_kept_copied_and_read_aloud_is_the_text(self):
        text = "값 $x^2$ 입니다.\n\n$$\ny = 1\n$$\n\n" + fenced("mermaid", FLOW) + "\n" + fenced("svg", SVG) + "\n끝"
        ident = self.say(text)
        for engine, browser in self.engines:
            for width in (1280, 390):
                with self.subTest(engine=engine, width=width):
                    page = self.screen(browser, width)
                    self.request_drawings(page)
                    self.settled(page)
                    self.assertEqual(page.evaluate("api('chats/H-1').then((d) => d.messages.at(-1).text)"), text)
                    with closing(self.s._connect()) as db:
                        self.assertEqual(db.execute("SELECT text FROM messages WHERE id=?", (ident,)).fetchone()[0], text)
                    copied = page.evaluate("""() => { const b = [...document.querySelectorAll('.bubble')].at(-1), s = getSelection(); s.selectAllChildren(b);
                        const e = new ClipboardEvent('copy', { clipboardData: new DataTransfer(), bubbles: true, cancelable: true }); b.dispatchEvent(e); const out = [e.defaultPrevented, e.clipboardData?.getData('text/plain')]; s.removeAllRanges(); return out; }""")
                    if engine == "chromium":  # WebKit does not let a made-up event carry the words
                        self.assertEqual(copied, [True, text])
                    else:
                        self.assertTrue(copied[0])
                    page.evaluate("window.put = []; Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText: async (t) => put.push(t) } })")
                    figure = page.locator(".md-figure").first

                    def press(button):
                        if width < 500:
                            button.tap()
                        elif engine == "chromium":
                            button.click()
                        else:  # Playwright's WebKit on macOS gives a mouse press to the page itself, on any page: the keyboard is used
                            button.focus()
                            page.keyboard.press("Enter")

                    press(figure.get_by_role("button", name="원문 보기"))
                    self.assertEqual(figure.locator("pre code").inner_text(), FLOW)
                    self.assertFalse(figure.locator("img").is_visible())
                    press(figure.get_by_role("button", name="코드 복사"))
                    self.until([FLOW], lambda: page.evaluate("put"))
                    back = figure.get_by_role("button", name="그림 보기")
                    back.focus()
                    self.say(f"새 말 {engine} {width}")
                    page.evaluate("refresh()")
                    page.locator(".bubble", has_text=f"새 말 {engine} {width}").wait_for()
                    self.assertTrue(figure.locator("pre code").is_visible(), "what was chosen stays through a new drawing of the screen")
                    self.assertTrue(page.evaluate("document.activeElement?.matches('.md-view')"), "and the keyboard where it was")
                    page.keyboard.press("Enter")
                    figure.locator("img").wait_for()
                    self.assertTrue(figure.locator("pre code").is_hidden())
                    self.assertEqual(page.locator(".picked").count(), 0, "a press on these is not a press on the message")
                    self.assertEqual(self.wrong, [])
                    with closing(self.s._connect()) as db:
                        db.execute("DELETE FROM messages WHERE text LIKE '새 말%'")
                        db.commit()

    def test_the_place_being_read_stays_when_a_picture_comes(self):
        tall = "flowchart TD\n" + "\n".join(f"  n{i} --> n{i + 1}" for i in range(8))
        self.say(fenced("mermaid", tall))
        for n in range(30):
            self.say(f"뒤에 온 말 {n}")
        for engine, browser in self.engines:
            for where in ("end", "middle"):
                with self.subTest(engine=engine, where=where):
                    held = []
                    page = self.screen(browser, 390, 700, held=held)
                    self.request_drawings(page)
                    page.wait_for_timeout(300)
                    box = page.locator(".scroll").last
                    box.evaluate("(s, where) => { s.scrollTop = where === 'end' ? s.scrollHeight : s.querySelector('.md-figure').closest('[data-message]').offsetHeight + 300; }", where)
                    page.wait_for_timeout(200)
                    mark = page.locator(".bubble", has_text="뒤에 온 말 29" if where == "end" else "뒤에 온 말 8").first
                    top = lambda: mark.evaluate("(e) => Math.round(e.getBoundingClientRect().top)")
                    was, height = top(), page.locator(".md-figure").evaluate("(e) => e.offsetHeight")
                    self.until(1, lambda: (page.wait_for_timeout(10), len(held))[1])
                    held[0].continue_()
                    self.settled(page)
                    page.wait_for_timeout(300)
                    self.assertNotEqual(page.locator(".md-figure").evaluate("(e) => e.offsetHeight"), height, "it did change its height")
                    self.assertLessEqual(abs(top() - was), 2)
                    self.say(f"새 말 {engine} {where}")
                    before = len(self.asked)
                    drawn = page.evaluate("async () => { await refresh(); draw(true); return [document.querySelectorAll('.md-image img').length, document.querySelectorAll('.md-figure[data-state=wait]').length]; }")
                    self.assertEqual(drawn, [1, 0], "drawn again at once from what was made before")
                    self.assertEqual([u for u in self.asked[before:] if "diagram" in u], [])
                    with closing(self.s._connect()) as db:
                        db.execute("DELETE FROM messages WHERE text LIKE '새 말%'")
                        db.commit()

    def test_what_is_selected_is_not_taken_away_by_a_picture(self):
        self.say(fenced("mermaid", FLOW))
        for engine, browser in self.engines:
            with self.subTest(engine=engine):
                held = []
                page = self.screen(browser, held=held)
                self.request_drawings(page)
                page.evaluate("getSelection().selectAllChildren(document.querySelector('.md-figure pre code'))")
                self.until(1, lambda: (page.wait_for_timeout(10), len(held))[1])
                held[0].continue_()
                self.when(page, "() => [...richPictures.values()].every((p) => p.state !== 'wait')")
                page.wait_for_timeout(200)
                self.assertEqual(page.evaluate("String(getSelection())"), FLOW)
                page.evaluate("getSelection().removeAllRanges()")
                page.locator(".md-image img").wait_for()
                self.assertEqual(self.wrong, [])

    def test_cards_and_the_task_page_draw_them_too(self):
        body = "근의 값 $x^2$\n\n" + fenced("mermaid", FLOW) + "\n" + fenced("svg", SVG)
        asked, chosen, done = (self.take(x) for x in ("질문", "결정", "검수"))
        self.c.contact("elm", "question", "주제", body, ref=asked)
        self.c.propose("elm", chosen, "고를 것", ["가", "나"], "가", body)
        self.handed_in("elm", done, 1, "completed", body, ["$y_1$", "합성 근거"], check=["$z$ 확인"], accept_if="$w$ 이면")
        for engine, browser in self.engines:
            for width in (1280, 390):
                with self.subTest(engine=engine, width=width):
                    page = self.screen(browser, width)
                    page.evaluate("document.querySelectorAll('details').forEach((d) => { d.open = true; })")
                    self.request_drawings(page)
                    self.settled(page)
                    cards = page.evaluate("(refs) => refs.map((r) => { const t = [...document.querySelectorAll('.decide, .card, .asked')].find((c) => c.textContent.includes(r) && c.querySelector('.md-figure')); return t ? [t.querySelectorAll('.tex').length > 0, t.querySelectorAll('.md-image img').length] : null; })", ["근의 값", "고를 것", "합성 근거"])
                    self.assertEqual(cards, [[True, 2]] * 3)
                    self.fits(page)
                    self.assertEqual(self.wrong, [])
                    page.goto(f"{self.url}#task/{done}")
                    page.locator(".prose .tex").first.wait_for()
                    page.evaluate("document.querySelectorAll('details').forEach((d) => { d.open = true; })")
                    self.request_drawings(page)
                    self.settled(page)
                    self.assertGreater(page.locator(".prose .md-image img").count(), 0)
                    self.fits(page)
                    self.assertEqual(self.wrong, [])
                    self.nothing_left_the_page()

    def test_a_swipe_on_a_picture_or_a_formula_does_not_start_a_reply(self):
        self.say("밀어서 답장하는 글\n\n" + fenced("mermaid", FLOW) + "\n$$\nx^2\n$$")
        swipe = """(selector) => { const el = document.querySelector(selector); el.scrollIntoView({ block: 'center' });
            const r = el.getBoundingClientRect(), x = Math.min(Math.max(r.left + r.width / 2, 130), innerWidth - 40), y = r.top + r.height / 2;
            const fire = (name, dx) => el.dispatchEvent(new PointerEvent(name, {
                bubbles: true, cancelable: true, pointerId: 1, pointerType: 'touch', isPrimary: true, clientX: x + dx, clientY: y }));
            fire('pointerdown', 0); for (const dx of [-30, -60, -90]) fire('pointermove', dx); fire('pointerup', -90);
            return document.querySelectorAll('.foot .replying').length; }"""
        for engine, browser in self.engines:
            with self.subTest(engine=engine):
                page = self.screen(browser, 390)
                self.request_drawings(page)
                self.settled(page)
                self.assertEqual([page.evaluate(swipe, s) for s in (".md-image img", ".md-math math", ".md-figure .md-view")], [0, 0, 0])
                self.assertEqual(page.evaluate(swipe, ".bubble .md-text"), 1, "beside them the same swipe does start one")
                self.assertEqual(self.wrong, [])

    def test_long_formulas_and_wide_pictures_stay_within_a_narrow_screen(self):
        long = " + ".join(f"x_{{{i}}}" for i in range(40))
        wide = "flowchart LR\n" + "\n".join(f"  n{i}[단계 {i}] --> n{i + 1}[단계 {i + 1}]" for i in range(12))
        self.say(f"앞 ${long}$ 뒤 $x$\n\n$$\n{long}\n$$\n\n" + fenced("mermaid", wide) + "\n" + fenced("mermaid", "flowchart LR\n  A[" + "긴" * 200 + "]"))
        for engine, browser in self.engines:
            with self.subTest(engine=engine):
                page = self.screen(browser, 344, 800)
                self.request_drawings(page)
                self.settled(page)
                self.fits(page)
                inline = page.locator(".tex.long[tabindex='0']")
                inline.wait_for()
                self.assertIsNone(page.locator(".tex:not(.long, .display)").get_attribute("tabindex"))
                inline.focus()
                inline.evaluate("e => e.scrollLeft = 40")
                page.evaluate("draw(true)")
                self.assertTrue(inline.evaluate("e => e === document.activeElement && e.scrollLeft === 40"))
                formula = page.locator(".md-math")
                self.assertTrue(formula.evaluate("(e) => e.scrollWidth > e.clientWidth"))
                formula.focus()
                self.assertTrue(formula.evaluate("(e) => e === document.activeElement"))
                if engine == "chromium":  # Playwright's WebKit does not move any focused box by the arrows
                    page.keyboard.press("ArrowRight")
                    self.until(True, lambda: formula.evaluate("(e) => e.scrollLeft > 0"))
                picture = page.locator(".md-image").first
                self.assertTrue(picture.evaluate("(e) => e.scrollWidth > e.clientWidth"), "a very wide one moves sideways instead of shrinking out of sight")
                self.assertGreater(picture.locator("img").evaluate("(i) => i.getBoundingClientRect().width"), 344)
                self.assertEqual(page.get_by_role("group", name="그림").count(), 2)
                self.assertEqual(self.wrong, [])


if __name__ == "__main__":
    unittest.main()
