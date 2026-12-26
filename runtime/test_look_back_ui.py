"""Synthetic browser checks for the compact history fold."""
from test_ui import Page


class ContextScreen(Page):
    def test_keyboard_mobile_open_and_html_is_text(self):
        task = self.c.give('elm', '합성 할 일')['task']
        self.c.propose('elm', task, '<b>가짜 제목</b>', ['가', '나'], '', '합성 이유')
        self.c.decide('D-1', '가')
        page = self.browser.new_page(viewport={'width': 320, 'height': 700}, has_touch=True, is_mobile=True)
        requests = []
        page.on('request', lambda r: requests.append(r.url) if '/api/look_back/' in r.url else None)
        page.goto(self.url + '#chat/H-1')
        summary = page.locator('details').filter(has=page.locator('summary b', has_text='맥락')).locator('summary')
        summary.wait_for()
        self.assertEqual(len(requests), 0)
        summary.focus()
        page.keyboard.press('Enter')
        page.get_by_text('이 갈래에서 정한 기록만 보여요.').wait_for()
        page.get_by_text('<b>가짜 제목</b> → 가', exact=True).wait_for()
        self.assertEqual(len(requests), 1)
        self.assertEqual(page.locator('details .item b').count(), 0)
        self.assertLessEqual(page.evaluate('document.documentElement.scrollWidth'), 320)

    def test_failure_retries_only_on_user_action(self):
        task = self.c.give('elm', '합성 할 일')['task']
        self.c.propose('elm', task, '형식', ['가', '나'], '', '합성 이유')
        self.c.decide('D-1', '가')
        page = self.browser.new_page()
        calls = []
        def answer(route):
            calls.append(route.request.url)
            if len(calls) == 1:
                route.fulfill(status=503, json={'message': '합성 실패'})
            else:
                route.continue_()
        page.route('**/api/look_back/**', answer)
        page.goto(self.url + '#chat/H-1')
        page.locator('summary').filter(has_text='맥락').click()
        retry = page.get_by_role('button', name='다시 시도')
        retry.wait_for()
        self.assertEqual(len(calls), 1)
        retry.click()
        page.get_by_text('형식 → 가', exact=True).wait_for()
        self.assertEqual(len(calls), 2)

    def test_old_server_response_does_not_draw_context(self):
        task = self.c.give('elm', '합성 할 일')['task']
        self.c.propose('elm', task, '형식', ['가', '나'], '', '합성 이유')
        self.c.decide('D-1', '가')
        page = self.browser.new_page()
        def old(route):
            response = route.fetch()
            data = response.json()
            data.pop('context', None)
            route.fulfill(response=response, json=data)
        page.route('**/api/chats/H-1*', old)
        page.goto(self.url + '#chat/H-1')
        page.locator('.messages').wait_for()
        self.assertEqual(page.locator('summary').filter(has_text='맥락').count(), 0)
