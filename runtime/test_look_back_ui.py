"""Synthetic browser check: the history is kept and served, the screen of a conversation no longer shows it."""
from test_ui import Page


class ContextGone(Page):
    def test_no_history_fold_and_nothing_asked_while_the_record_stays_readable(self):
        task = self.c.give('elm', '합성 할 일')['task']
        self.c.propose('elm', task, '형식', ['가', '나'], '', '합성 이유')
        self.c.decide('D-1', '가')
        for width in (320, 1280):
            with self.subTest(width=width):
                page = self.browser.new_page(viewport={'width': width, 'height': 700})
                requests = []
                page.on('request', lambda r: requests.append(r.url) if '/api/look_back/' in r.url else None)
                page.goto(self.url + '#chat/H-1')
                page.locator('.messages').wait_for()
                self.assertEqual(page.locator('#context').count(), 0)
                self.assertEqual(page.locator('summary').filter(has_text='맥락').count(), 0)
                self.assertEqual(requests, [])
                items = page.evaluate("fetch('/api/look_back/H-1').then((r) => r.json())")['items']
                self.assertIn('형식', [x['title'] for x in items])
                page.close()
