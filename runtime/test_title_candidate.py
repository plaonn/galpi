from contextlib import closing

from chat import Chats, NAME_IT, NAME_WELL
from store import USER
from test_chat import ChatCase


class TitleCandidate(ChatCase):
    def title_auto(self, ref):
        with closing(self.s._connect()) as db:
            return tuple(db.execute('SELECT title,auto FROM chats WHERE id=?', (int(ref[2:]),)).fetchone())

    def test_first_words_anchor_reply_and_explicit_names(self):
        base, anchor = self.say('처음 질문은 어떤가요?')
        # each side takes its own first words: the typed text, or the anchor message it starts from
        for side, expected in ((self.c.start('elm', '첫 질문은 어떤가요?', parent=base, once='draft')['id'], '첫 질문은 어떤가요'),
                               (self.c.start('elm', message=anchor)['id'], '처음 질문은 어떤가요'),
                               (self.c.open('elm', message=anchor)['id'], '처음 질문은 어떤가요')):
            self.assertEqual(self.title_auto(side), (expected, 3))
            self.assertTrue(next(c for c in self.c.state()['chats'] if c['id'] == side).get('provisional'))
            self.assertNotIn('title_hint', self.c.read(side, me='elm'))
            self.assertNotIn('title_hint', self.c.read(side, me='lark'))
            _, m = self.say('다음 질문은 어떤가요?', chat=side)
            self.assertEqual(self.title_auto(side), (expected, 3))
            self.assertEqual(self.c.reply('elm', side, [m], '그렇습니다.', 'answered')['title_hint'], NAME_WELL)
            self.assertEqual(self.c.read(side, me='elm')['title_hint'], NAME_WELL)
            self.assertNotIn('title_hint', self.c.read(side, me='lark'))
            self.c.change('elm', side, '질문에 대한 설명')
            self.assertEqual(self.title_auto(side), ('질문에 대한 설명', 1))
            self.assertNotIn('provisional', next(c for c in self.c.state()['chats'] if c['id'] == side))
            self.c.change(USER, side, '내가 정한 제목')
            self.refused('사용자가 정한', self.c.change, 'elm', side, '바꾼 제목')
        self.assertEqual(self.c.start('elm', '첫 질문은 어떤가요?', parent=base, once='draft')['id'], self.c.start('elm', '첫 질문은 어떤가요?', parent=base, once='draft')['id'])

    def test_open_returns_the_provisional_title_it_just_set(self):
        base, anchor = self.say('처음 질문은 어떤가요?')
        opened = self.c.open('elm', message=anchor)
        self.assertEqual(opened['title'], '처음 질문은 어떤가요')
        self.assertEqual(self.title_auto(opened['id']), ('처음 질문은 어떤가요', 3))

    def test_empty_short_and_meaningless_input_keeps_the_fallback(self):
        self.refused('메시지', self.c.start, 'elm', '', parent=self.home['elm'])  # empty text is refused, not named
        for text in ('응', 'ㅇㅋ ㄱㄱ', '그거 해줘', '...', '숙소'):
            side = self.c.start('elm', text, parent=self.home['elm'])['id']
            self.assertEqual(self.title_auto(side), ('새 갈래', 2), repr(text))
            self.assertEqual(self.c.read(side, me='elm')['title_hint'], NAME_IT, repr(text))
        side = self.c.start('elm', message=self.say('응')[1])['id']
        self.assertEqual(self.title_auto(side), ('새 갈래', 2))
        self.c.say(side, '뒤늦은 구체적인 질문')
        self.assertEqual(self.title_auto(side), ('새 갈래', 2))

    def test_explicit_user_project_and_legacy_auto2_real_names_are_protected(self):
        explicit = self.c.start('elm', '첫 메시지 내용', title='직접 정한 제목', parent=self.home['elm'])['id']
        self.assertEqual(self.title_auto(explicit), ('직접 정한 제목', 0))
        self.assertNotIn('provisional', next(c for c in self.c.state()['chats'] if c['id'] == explicit))
        legacy = self.c.start('elm', '응', parent=self.home['elm'])['id']
        with closing(self.s._connect()) as db:
            db.execute('UPDATE chats SET title=? WHERE id=?', ('예전 진짜 이름', int(legacy[2:])))
        Chats(self.s)
        self.assertEqual(self.title_auto(legacy), ('예전 진짜 이름', 2))
        self.assertNotIn('provisional', next(c for c in self.c.state()['chats'] if c['id'] == legacy))
        self.assertNotIn('title_hint', self.c.read(legacy, me='elm'))
        _, m = self.say('후속 질문', chat=legacy)
        self.c.reply('elm', legacy, [m], '맡을게요', 'taking', '새 작업 이름', '끝', self.at(3))
        self.assertEqual(self.title_auto(legacy), ('예전 진짜 이름', 2))

    def test_legacy_auto3_stays_until_existing_assistant_rename(self):
        side = self.c.start('elm', '새 질문', parent=self.home['elm'])['id']
        with closing(self.s._connect()) as db:
            db.execute('UPDATE chats SET title=?,auto=3 WHERE id=?', ('이전에 추출한 제목', int(side[2:])))
        Chats(self.s)
        self.assertEqual(self.title_auto(side), ('이전에 추출한 제목', 3))
        self.assertNotIn('title_hint', self.c.read(side, me='elm'))
        _, m = self.say('추가 질문', chat=side)
        self.assertEqual(self.c.reply('elm', side, [m], '답입니다.', 'answered')['title_hint'], NAME_WELL)
        self.assertEqual(self.title_auto(side), ('이전에 추출한 제목', 3))
        self.c.change('elm', side, '비서가 정한 제목')
        self.assertEqual(self.title_auto(side), ('비서가 정한 제목', 1))

    def test_project_task_title_and_archive(self):
        project = self.c.project('elm', '여행 계획')['id']
        p = self.c.start('elm', '언제 갈까요?', project=project)['id']
        self.assertEqual(self.title_auto(p), ('여행 계획', 0))
        side = self.c.start('elm', '맡길 질문', parent=self.home['elm'])['id']
        m = self.c.read(side)['waiting'][0]['id']
        task = self.c.reply('elm', side, [m], '맡을게요', 'taking', '여행 숙소 비교', '끝', self.at(3))['task']['id']
        self.assertEqual(self.title_auto(side), ('여행 숙소 비교', 1))
        self.c.say_on_task(task, '추가 요구 사항')
        self.assertEqual(self.title_auto(side), ('여행 숙소 비교', 1))
        archived = self.c.start('elm', '보관할 질문', parent=self.home['elm'])['id']
        wait = self.c.read(archived)['waiting']
        self.c.change(USER, archived, archived=True, anyway=True, unanswered=[m['id'] for m in wait])
        self.refused('보관한 대화', self.c.say, archived, '다시 질문')
        self.assertEqual(self.title_auto(archived), ('보관할 질문', 3))

    def test_user_task_and_task_messages_do_not_extract_a_title(self):
        side = self.c.start('elm', '제목 없는 요청', parent=self.home['elm'])['id']
        message = self.c.read(side)['waiting'][0]['id']
        task = self.c.give_message(message)['task']
        self.assertEqual(self.title_auto(side), ('제목 없는 요청', 3))
        self.c.say_on_task(task, '작업에 대한 추가 질문')
        self.assertEqual(self.title_auto(side), ('제목 없는 요청', 3))
        other = self.c.start('elm', '다른 요청', parent=self.home['elm'])['id']
        message = self.c.read(other)['waiting'][0]['id']
        self.c.give_message(message, title='사용자가 입력한 작업 제목')
        self.assertEqual(self.title_auto(other), ('사용자가 입력한 작업 제목', 3))
