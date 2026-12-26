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
        for side in (self.c.start('elm', '첫 질문은 어떤가요?', parent=base, once='draft')['id'],
                     self.c.start('elm', message=anchor)['id'],
                     self.c.open('elm', message=anchor)['id']):
            self.assertEqual(self.title_auto(side), ('새 갈래', 2))
            self.assertEqual(self.c.read(side, me='elm')['title_hint'], NAME_IT)
            self.assertNotIn('title_hint', self.c.read(side, me='lark'))
            _, m = self.say('다음 질문은 어떤가요?', chat=side)
            self.assertEqual(self.title_auto(side), ('새 갈래', 2))
            self.assertEqual(self.c.reply('elm', side, [m], '그렇습니다.', 'answered')['title_hint'], NAME_IT)
            self.c.change('elm', side, '질문에 대한 설명')
            self.assertEqual(self.title_auto(side), ('질문에 대한 설명', 1))
            self.c.change(USER, side, '내가 정한 제목')
            self.refused('사용자가 정한', self.c.change, 'elm', side, '바꾼 제목')
        self.assertEqual(self.c.start('elm', '첫 질문은 어떤가요?', parent=base, once='draft')['id'], self.c.start('elm', '첫 질문은 어떤가요?', parent=base, once='draft')['id'])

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
        self.assertEqual(self.title_auto(archived), ('새 갈래', 2))

    def test_user_task_and_task_messages_do_not_extract_a_title(self):
        side = self.c.start('elm', '제목 없는 요청', parent=self.home['elm'])['id']
        message = self.c.read(side)['waiting'][0]['id']
        task = self.c.give_message(message)['task']
        self.assertEqual(self.title_auto(side), ('새 갈래', 2))
        self.c.say_on_task(task, '작업에 대한 추가 질문')
        self.assertEqual(self.title_auto(side), ('새 갈래', 2))
        other = self.c.start('elm', '다른 요청', parent=self.home['elm'])['id']
        message = self.c.read(other)['waiting'][0]['id']
        self.c.give_message(message, title='사용자가 입력한 작업 제목')
        self.assertEqual(self.title_auto(other), ('사용자가 입력한 작업 제목', 3))
