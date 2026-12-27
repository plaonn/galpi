"""Synthetic browser checks for the compact history fold."""
from datetime import datetime, timedelta, timezone

from test_ui import Page


class ContextScreen(Page):
    def test_permission_effect_appears_in_line_and_expanded_item(self):
        task = self.c.give('elm', '합성 할 일')['task']
        card = self.c.propose('elm', task, '합성 권한', ['멈춤', '진행'], '', '합성 이유', 'permission', effects=['grant', 'deny'])['decision']['id']
        self.c.decide(card, '진행')
        page = self.browser.new_page()
        page.goto(self.url + '#chat/H-1')
        page.locator('#context summary').get_by_text('허용하지 않음').wait_for()
        page.locator('#context summary').click()
        page.locator('#context .context-item').get_by_text('허용하지 않음', exact=False).wait_for()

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
        self.assertEqual(page.locator('details .context-item b').count(), 0)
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


class ContextAcross(Page):
    """What the fold asks for, keeps and draws while conversations and their words change."""

    def setUp(self):
        super().setUp()
        self.c.state()  # the base conversation is there

    def chosen(self, chat, title, value='가'):
        self.c.say(chat, title + ' 해 줘', cards=[])
        word = self.c.read(chat, me='elm')['waiting'][-1]['id']
        task = self.c.reply('elm', chat, [word], '맡을게요', 'taking', title, '끝', datetime.now(timezone.utc) + timedelta(hours=3))['task']['id']
        self.decided(task, title, value)
        return task

    def decided(self, task, title, value='가'):
        card = self.c.propose('elm', task, title, [value, '다른 안'], '', '합성 이유')['decision']['id']
        self.c.decide(card, value)

    def open_page(self, chat='H-1', **viewport):
        page = self.browser.new_page(**viewport)
        self.asked = []
        page.on('request', lambda r: self.asked.append(r.url) if '/api/look_back/' in r.url else None)
        page.goto(self.url + '#chat/' + chat)
        return page

    def fold(self, page):
        return page.locator('#context > summary')

    def listed(self, page):
        return page.locator('#context .context-item')

    def test_six_conversations_ask_nothing_until_one_is_opened(self):
        chats = [self.c.open('elm', f'갈래 {i}')['id'] for i in range(6)]
        for i, chat in enumerate(chats):
            self.chosen(chat, f'형식 {i}')
        page = self.open_page(chats[0])
        for i, chat in enumerate(chats):
            page.evaluate('(to) => { location.hash = to; }', f'#chat/{chat}')
            self.fold(page).filter(has_text=f'형식 {i} → 가').wait_for()
        self.assertEqual(self.asked, [])
        self.fold(page).click()
        page.get_by_text(f'형식 5 → 가', exact=True).wait_for()
        self.assertEqual(len(self.asked), 1)

    def test_a_late_answer_is_not_drawn_in_another_conversation(self):
        first, second = (self.c.open('elm', name)['id'] for name in ('첫 갈래', '둘째 갈래'))
        self.chosen(first, '첫 형식')
        self.chosen(second, '둘째 형식')
        page = self.open_page(first)
        held = []
        page.route(f'**/api/look_back/{first}*', lambda route: held.append(route))
        self.fold(page).click()
        page.get_by_text('불러오는 중…').wait_for()
        page.evaluate('(to) => { location.hash = to; }', f'#chat/{second}')
        self.fold(page).filter(has_text='둘째 형식').wait_for()
        self.fold(page).click()
        page.get_by_text('둘째 형식 → 가', exact=True).wait_for()
        held[0].continue_()
        page.wait_for_timeout(500)
        self.assertEqual(self.listed(page).count(), 1)
        self.assertEqual(page.get_by_text('첫 형식 → 가', exact=True).count(), 0)

    def test_it_stays_open_and_keeps_its_list_while_it_asks_again_and_when_that_fails(self):
        task = self.chosen('H-1', '처음 형식')
        page = self.open_page()
        self.fold(page).click()
        page.get_by_text('처음 형식 → 가', exact=True).wait_for()
        held = []
        page.route('**/api/look_back/**', lambda route: held.append(route))
        self.c.say('H-1', '다음 말', cards=[])  # the user's last words changed
        page.get_by_text('불러오는 중…').wait_for(timeout=10000)
        self.assertTrue(page.locator('#context').evaluate('e => e.open'))
        self.assertEqual(self.listed(page).count(), 1)
        held[0].fulfill(status=503, json={'message': '합성 실패'})
        retry = page.get_by_role('button', name='다시 시도')
        retry.wait_for()
        self.assertEqual((self.listed(page).count(), len(held)), (1, 1))
        page.wait_for_timeout(500)
        self.assertEqual(len(held), 1)  # not asked over and over
        page.unroute('**/api/look_back/**')
        retry.click()
        page.get_by_text('그 뒤 내 말 1').wait_for()
        self.assertEqual(len(self.asked), 3)
        self.c.open('elm', '맥락과 무관한 갈래')  # something else was written
        page.get_by_text('맥락과 무관한 갈래').first.wait_for(state='attached', timeout=10000)
        self.decided(task, '새 형식')
        page.get_by_text('새 형식 → 가', exact=True).wait_for(timeout=10000)
        self.assertEqual((len(self.asked), self.listed(page).count()), (4, 2))
        q = self.c.contact('elm', 'question', '시간', '언제?', task)['contact']
        self.s.record_answer('elm', q, '비서가 옮긴 여섯 시')  # something new to list, and not a word of the user's with it
        page.get_by_text('시간 → 비서가 옮긴 여섯 시', exact=True).wait_for(timeout=10000)
        self.assertEqual((len(self.asked), self.listed(page).count()), (5, 3))

    def test_more_pages_stay_and_so_does_the_place_in_them(self):
        task = self.chosen('H-1', '형식 0')
        for i in range(1, 25):
            self.decided(task, f'형식 {i}')
        page = self.open_page(viewport={'width': 800, 'height': 700})
        self.fold(page).click()
        self.listed(page).nth(19).wait_for(state='attached')
        more = page.get_by_role('button', name='더 보기')
        more.focus()
        page.keyboard.press('Enter')
        self.listed(page).nth(24).wait_for(state='attached')
        self.assertEqual((self.listed(page).count(), len(self.asked)), (25, 2))
        box = page.locator('#context-list')
        box.evaluate('e => { e.scrollTop = 400; }')
        self.decided(task, '새 형식')
        page.get_by_text('새 형식 → 가', exact=True).wait_for(state='attached', timeout=10000)
        self.assertEqual((self.listed(page).count(), len(self.asked)), (26, 4))  # both pages again, then swapped in together
        self.assertEqual(box.evaluate('e => e.scrollTop'), 400)

    def test_it_leads_to_the_words_or_to_the_talk_of_the_time(self):
        self.chosen('H-1', '형식')
        task = self.c.give('elm', '그만둘 일')['task']
        self.c.act(task, 1, 'stop')
        q = self.c.contact('elm', 'question', '시간', '언제?', 'T-1')['contact']
        self.c.answer(q, '여섯 시에 하자')
        for i in range(30):
            self.c.say('H-1', f'뒤의 말 {i}', cards=[])
        page = self.open_page(viewport={'width': 800, 'height': 700})
        self.fold(page).click()
        answer = self.listed(page).filter(has_text='시간 → 여섯 시에 하자')
        answer.get_by_text('내가 답함').wait_for()
        answer.get_by_text('원문 보기').click()
        page.locator('.target', has_text='여섯 시에 하자').wait_for()
        choice = self.listed(page).filter(has_text='형식 → 가')
        choice.get_by_text('그때 대화 보기').click()
        page.locator('.target', has_text='맡을게요').wait_for()
        stopped = self.listed(page).filter(has_text='그만둘 일')
        stopped.get_by_text('그만둠').wait_for()
        stopped.get_by_text('내가 끝냄').wait_for()
        self.assertEqual(len(self.asked), 1)  # reading what it leads to asks for nothing again

    def test_one_line_on_a_narrow_screen_and_all_by_keyboard(self):
        long = '아주긴낱말' * 30
        self.chosen('H-1', long[:100], long[:180])
        page = self.open_page(viewport={'width': 320, 'height': 700}, has_touch=True, is_mobile=True)
        line = page.locator('#context .steps-now')
        line.wait_for()
        self.assertLess(line.bounding_box()['height'], 26)
        self.fold(page).focus()
        page.keyboard.press('Enter')
        self.listed(page).first.wait_for()
        self.assertLessEqual(page.evaluate('document.documentElement.scrollWidth'), 320)
        self.assertLessEqual(page.locator('#context-list').evaluate('e => e.scrollWidth - e.clientWidth'), 0)
        for _ in range(3):
            page.keyboard.press('Tab')
            if page.evaluate('document.activeElement.textContent') == '그때 대화 보기':
                break
        self.assertEqual(page.evaluate('document.activeElement.textContent'), '그때 대화 보기')
        page.keyboard.press('Enter')
        page.wait_for_function('location.hash.split("/").length === 3')
