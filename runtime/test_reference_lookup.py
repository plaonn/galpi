"""Bounded synthetic reference lookup and browser integration."""

from contextlib import closing
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlencode, urlsplit

import test_ui


class References(test_ui.Page):
    names = {"elm", "oak"}
    say = test_ui.Written.say
    screen = test_ui.Written.screen

    def setUp(self):
        super().setUp()
        self.c.say("H-1", "합성 대화")
        self.other = self.below("H-1", "다른 갈래")
        self.c.say(self.other, "합성 작업")
        message = self.c.read(self.other)["waiting"][-1]["id"]
        self.task = self.c.reply("elm", self.other, [message], "네", "taking", "같은 비서 작업", "끝", datetime.now(timezone.utc) + timedelta(hours=3))["task"]["id"]
        self.foreign = self.take("다른 비서 작업")
        self.s._run(lambda db, now: db.execute("UPDATE tasks SET worker=? WHERE id=?", ("oak", int(self.foreign[2:]))))
        self.assertNotIn(self.task, self.c.show("H-1")["tasks"])
        until = datetime.now(timezone.utc) + timedelta(hours=1)
        self.watch = self.s.start_watch("elm", "같은 비서 추적", "대상1", "조건", 5, until)["watch"]["id"]
        self.foreign_run = self.s.start_watch("oak", "다른 실행자", "대상2", "조건", 5, until, requester="elm")["watch"]["id"]
        self.foreign_requester = self.s.start_watch("elm", "다른 요청자", "대상3", "조건", 5, until, requester="oak")["watch"]["id"]

    def path(self, ids, chat="H-1"):
        return f"/api/refs/{chat}?" + urlencode({"ids": ",".join(ids)})

    def test_scoped_lookup_is_bounded_and_non_disclosing(self):
        page = self.screen()
        get = lambda ids, chat="H-1": page.request.get(self.url.rstrip("/") + self.path(ids, chat)).json()
        ids = [self.task, self.watch, self.foreign, self.foreign_run, self.foreign_requester, "T-999999999", "W-999999999", self.task]
        self.assertEqual(get(ids), {"refs": [{"id": self.task, "title": "같은 비서 작업"}, {"id": self.watch, "title": "같은 비서 추적"}]})
        self.assertEqual(get([self.foreign]), get(["T-999999999"]))
        self.assertEqual(get([self.foreign_run]), get(["W-999999999"]))
        self.assertEqual(get(ids, "H-999999999"), {"refs": []})
        self.assertEqual(get(["T-1"] * 33), {"refs": []})
        self.assertEqual(get(["T-" + "9" * 13]), {"refs": []})
        self.assertEqual(get(["H-1"]), {"refs": []})
        self.assertEqual(get(["T-123456789012"] * 40), {"refs": []})
        with closing(self.s._connect()) as db:
            plan = db.execute("EXPLAIN QUERY PLAN SELECT owner FROM runs WHERE watch=? ORDER BY id DESC LIMIT 1", (1,)).fetchall()
        self.assertTrue(any("runs_by_watch" in r[3] for r in plan), plan)
        until = datetime.now(timezone.utc) + timedelta(hours=1)
        self.s.start_watch("oak", "이어받은 추적", "대상1", "조건", 5, until, take_over_reason="합성 인계")
        self.assertEqual(get([self.watch]), get(["W-999999999"]))
        self.c.hide("elm", True)
        self.assertEqual(get(ids), {"refs": []})
        self.c.hide("elm", False)
        self.names = {"oak"}
        self.assertEqual(get(ids), {"refs": []})

    def test_cross_branch_watch_rename_and_view_in_both_engines(self):
        text = f"참조 #{self.task} #{self.watch} #{self.foreign} #{self.foreign_run} #T-999999999"
        self.say(text)
        chrome = self.browser
        for kind in ("chromium", "webkit"):
            self.s._run(lambda db, now: (db.execute("UPDATE tasks SET title=? WHERE id=?", ("같은 비서 작업", int(self.task[2:]))),
                                         db.execute("UPDATE watches SET title=? WHERE id=?", ("같은 비서 추적", int(self.watch[2:])))))
            browser = chrome if kind == "chromium" else self.play.webkit.launch()
            if browser is not chrome:
                self.addCleanup(browser.close)
            self.browser = browser
            page = self.screen(344, 800)
            bubble = page.locator(".bubble").filter(has_text=f"#{self.foreign}").last
            bubble.locator(f'a[href="#task/{self.task}"]').wait_for()
            bubble.locator(f'a[href="/{self.watch}"]').wait_for()
            self.assertIn(f"#{self.foreign} #{self.foreign_run} #T-999999999", bubble.inner_text())
            self.assertEqual(bubble.locator(f'a[href="/{self.watch}"]').inner_text(), "같은 비서 추적")
            self.assertEqual(page.evaluate("""id => { const a = document.querySelector(`a[href="/${id}"]`), r = document.createRange(), s = getSelection();
              r.selectNodeContents(a); s.removeAllRanges(); s.addRange(r); const e = new ClipboardEvent('copy', {clipboardData:new DataTransfer(),bubbles:true,cancelable:true});
              a.dispatchEvent(e); s.removeAllRanges(); return e.clipboardData.getData('text/plain'); }""", self.watch), f"#{self.watch}")
            self.assertLessEqual(bubble.evaluate("e => e.getBoundingClientRect().right"), 344)
            self.assertEqual(self.wrong, [])
            self.s._run(lambda db, now: (db.execute("UPDATE tasks SET title=? WHERE id=?", ("새 작업", int(self.task[2:]))),
                                         db.execute("UPDATE watches SET title=? WHERE id=?", ("새 추적 <img src=x>", int(self.watch[2:])))))
            page.evaluate("() => refresh(true)")
            bubble.locator(f'a[href="#task/{self.task}"]').get_by_text("새 작업").wait_for()
            bubble.locator(f'a[href="/{self.watch}"]').get_by_text("새 추적 <img src=x>").wait_for()
            self.assertEqual(bubble.locator("img, script").count(), 0)
            page.context.close()
        self.browser = chrome

    def test_late_lookup_cannot_reach_a_different_view(self):
        self.say(f"대기 #{self.watch}")
        context = self.browser.new_context()
        self.addCleanup(context.close)
        page = context.new_page()
        page.add_init_script("""(() => { const original = window.fetch;
          window.fetch = (path, options) => String(path).startsWith('/api/refs/')
            ? new Promise(resolve => { window.finishRef = resolve; }) : original(path, options); })();""")
        page.goto(self.url + "#chat/H-1")
        page.wait_for_function("() => typeof window.finishRef === 'function'")
        page.evaluate("id => { location.hash = '#chat/' + id; }", self.other)
        page.wait_for_function("id => current?.chat?.id === id", arg=self.other)
        page.evaluate("id => finishRef(new Response(JSON.stringify({refs:[{id, title:'늦은 이전 제목'}]}), {status:200, headers:{'Content-Type':'application/json'}}))", self.watch)
        page.wait_for_timeout(100)
        self.assertNotIn("늦은 이전 제목", page.locator("#main").inner_text())
        self.assertFalse(page.evaluate("() => [...(writtenLookup?.refs?.values() || [])].some(x => x.title === '늦은 이전 제목')"))

    def test_more_than_32_references_makes_no_lookup(self):
        self.say(" ".join(f"#W-{i}" for i in range(1000, 1033)))
        page = self.screen()
        page.wait_for_timeout(300)
        self.assertFalse(any("/api/refs/" in url for url in self.asked))
        self.assertIn("#W-1032", page.locator(".bubble").last.inner_text())

    def test_only_renderable_references_are_requested_once(self):
        self.say(f'#{self.watch} #{self.watch} `#W-8001` "#W-8002" [#W-8003](https://example.invalid/x)\n\n> #W-8004\n\n```\n#W-8005\n```')
        page = self.screen()
        page.locator(f'a[href="/{self.watch}"]').first.wait_for()
        calls = [url for url in self.asked if "/api/refs/" in url]
        self.assertEqual(len(calls), 1)
        self.assertEqual(parse_qs(urlsplit(calls[0]).query)["ids"], [self.watch])
