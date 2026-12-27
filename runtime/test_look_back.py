"""Synthetic checks for conversation history discovery."""

from contextlib import closing, suppress
import json
import sqlite3
import threading
from unittest import mock

from test_chat import ChatCase
from store import Refused


class Earlier(ChatCase):
    def test_short_history_is_unchanged_and_other_assistants_cannot_read(self):
        chat = self.home["elm"]
        self.c.say(chat, "합성 메시지")
        self.assertNotIn("earlier", self.c.read(chat, me="elm"))
        with self.assertRaisesRegex(Refused, "읽을 수 있는 내 대화가 아닙니다"):
            self.c.read(chat, me="lark")

    def test_owner_is_told_when_recent_history_is_omitted(self):
        chat = self.home["elm"]
        for i in range(12):
            self.c.say(chat, f"합성 메시지 {i}")
            waiting = self.c.read(chat, me="elm")["waiting"]
            self.c.reply("elm", chat, [waiting[-1]["id"]], "확인했어요", "answered")
        result = self.c.read(chat, me="elm")
        self.assertGreater(result["earlier"]["messages"], 0)
        self.assertGreater(result["earlier"]["from_user"], 0)
        self.assertIn("없거나 안 바뀌었다는 뜻은 아닙니다", result["earlier"]["next"])
        self.assertNotIn("earlier", self.c.read(chat, before=result["recent"][0]["id"], me="elm"))


class Lookup(ChatCase):
    def lookup(self, **kwargs):
        from look_back import lookup
        return lookup(self.s, self.home['elm'], 'elm', **kwargs)

    def test_unread_is_counted_not_returned_then_visible_when_read(self):
        chat = self.home['elm']
        self.c.say(chat, '합성 감자 문장')
        before = self.rows()
        answer = self.lookup(query='합성 감자')
        self.assertEqual(answer['messages'], [])
        self.assertEqual(answer['unread'], 1)
        self.assertEqual(self.rows(), before)
        self.c.read(chat, me='elm')
        answer = self.lookup(query='합성 감자')
        self.assertEqual(answer['messages'][0]['text'], '합성 감자 문장')

    def test_wrong_chat_and_altered_cursor_are_refused(self):
        from look_back import lookup
        chat = self.home['elm']
        for i in range(12):
            self.c.say(chat, f'합성 검색 {i}')
        self.c.read(chat, me='elm')
        result = self.lookup(query='합성')
        cursor = result['cursor']
        with self.assertRaises(Refused):
            self.lookup(query='다른말', cursor=cursor)
        with self.assertRaises(Refused):
            self.lookup(query='합성', cursor=cursor[:-1] + ('A' if cursor[-1] != 'A' else 'B'))
        import base64, json
        raw = base64.urlsafe_b64decode(cursor + '=' * (-len(cursor) % 4))
        payload = json.loads(raw[32:])
        payload['before'] = 999999
        altered = base64.urlsafe_b64encode(raw[:32] + json.dumps(payload, separators=(',', ':'), ensure_ascii=False).encode()).decode().rstrip('=')
        with self.assertRaises(Refused):
            self.lookup(query='합성', cursor=altered)
        with self.assertRaises(Refused):
            lookup(self.s, self.home['lark'], 'elm')

    def test_search_and_message_pages_are_bounded(self):
        chat = self.home['elm']
        self.c.say(chat, '합성 ' + '가' * 19990 + ' 끝말')
        self.c.read(chat, me='elm')
        out = self.lookup(query='끝말')
        self.assertEqual(len(out['messages']), 1)
        self.assertLessEqual(out['scanned_chars'], 600000)
        ident = out['messages'][0]['id']
        page = self.lookup(message=ident)
        self.assertEqual(len(page['message']['text']), 2000)
        parts = [page['message']['text']]
        while 'cursor' in page:
            page = self.lookup(message=ident, cursor=page['cursor'])
            parts.append(page['message']['text'])
        self.assertTrue(''.join(parts).endswith('끝말'))

    def test_same_second_pages_do_not_repeat_or_omit(self):
        task = self.take()['id']
        for i in range(25):
            self.c.propose('elm', task, f'형식 {i}', ['가', '나'], '', '합성 이유')
            self.c.decide(f'D-{i+1}', '가')
        one = self.lookup()
        two = self.lookup(cursor=one['cursor'])
        ids = [x['id'] for x in one['items'] + two['items'] if x['kind'] == 'decision']
        self.assertEqual(len(ids), 25)
        self.assertEqual(len(set(ids)), 25)

    def test_query_continues_with_bounded_scan(self):
        from contextlib import closing
        chat = int(self.home['elm'].split('-')[1])
        with closing(self.s._connect()) as db:
            db.execute('BEGIN')
            db.executemany('INSERT INTO messages(chat,sender,text,at,handled_at) VALUES(?,?,?,?,?)',
                           [(chat, 'elm', '오래된 표적' if i == 0 else '합성 보통말', self.now, self.now) for i in range(2100)])
            db.execute('COMMIT')
        first = self.lookup(query='표적')
        self.assertEqual(first['messages'], [])
        self.assertFalse(first['searched_to_start'])
        self.assertLessEqual(first['scanned'], 2000)
        second = self.lookup(query='표적', cursor=first['cursor'])
        self.assertEqual(second['messages'][0]['text'], '오래된 표적')
        self.assertTrue(second['searched_to_start'])

    def test_lookup_while_writer_holds_lock(self):
        from contextlib import closing
        with closing(self.s._connect()) as db:
            db.execute('BEGIN IMMEDIATE')
            try:
                self.assertEqual(self.lookup()['chat'], self.home['elm'])
            finally:
                db.execute('ROLLBACK')

    def test_current_parent_only(self):
        top = self.c.open('elm', '상위 합성')['id']
        child = self.c.start('elm', '하위 합성', parent=top)['id']
        from look_back import lookup
        result = lookup(self.s, child, 'elm')
        self.assertEqual(result['parent']['chat'], top)
        self.assertTrue(result['parent']['has_parent'])
        self.assertNotIn('messages', result['parent'])

    def test_large_history_scan_limits_and_full_continuation(self):
        from contextlib import closing
        task = self.take()['id']
        chat = int(self.home['elm'].split('-')[1])
        tid = int(task.split('-')[1])
        with closing(self.s._connect()) as db:
            db.execute('BEGIN')
            db.executemany('INSERT INTO messages(chat,sender,text,at,handled_at) VALUES(?,?,?,?,?)',
                           ((chat, 'elm', '표적 ' + '가' * 19990 if i == 0 else '합성 일반말', self.now, self.now) for i in range(20000)))
            db.executemany('INSERT INTO decisions(task,actor,title,options,advice,reason,at,choice,decided_at) VALUES(?,?,?,?,?,?,?,?,?)',
                           ((tid, 'elm', f'항목 {i}', '[]', '', '합성', self.now, '가', self.now) for i in range(5000)))
            db.execute('COMMIT')
        summary = self.lookup()
        self.assertEqual(summary['settled']['decisions'], 5000)
        token = None
        pages, found = 0, []
        while True:
            page = self.lookup(query='표적', cursor=token)
            self.assertLessEqual(page['scanned'], 2000)
            self.assertLessEqual(page['scanned_chars'], 600000)
            pages += 1
            found.extend(page['messages'])
            if page['searched_to_start']:
                self.assertEqual(len(found), 1)
                break
            self.assertIn('cursor', page)
            token = page['cursor']
        self.assertGreaterEqual(pages, 10)

    def test_sources_and_user_later_words_do_not_change_choice(self):
        task = self.take()['id']
        self.c.propose('elm', task, '형식', ['가', '나'], '', '합성 이유', 'choice')
        self.c.decide('D-1', '가')
        old = next(x for x in self.lookup()['items'] if x['id'] == 'D-1')
        self.c.say(self.home['elm'], '나로 바꾸자', cards=[])
        new = next(x for x in self.lookup()['items'] if x['id'] == 'D-1')
        self.assertEqual((old['value'], new['value']), ('가', '가'))
        self.assertGreater(new['user_words_since']['count'], old['user_words_since']['count'])
        q = self.c.contact('elm', 'question', '시간', '언제?', task)['contact']
        self.c.answer(q, '여섯 시')
        unread = next(x for x in self.lookup()['items'] if x['id'] == q)
        self.assertEqual(unread['source'], '사용자가 답함')
        self.assertEqual(unread['value'], '')
        self.c.read(self.home['elm'], me='elm')
        read = next(x for x in self.lookup()['items'] if x['id'] == q)
        self.assertEqual(read['value'], '여섯 시')
        q2 = self.c.contact('elm', 'question', '장소', '어디?', task)['contact']
        self.s.record_answer('elm', q2, '여기')
        passed = next(x for x in self.lookup()['items'] if x['id'] == q2)
        self.assertEqual(passed['source'], '비서가 옮긴 답')


class Seen(ChatCase):
    """The same history through each way in: the tool's lookup, the read of a conversation and the user's screen. All made up."""

    def look(self, chat, who=None, **more):
        from look_back import lookup
        return lookup(self.s, chat, who, **more)

    def items(self, chat, who=None):
        found, cursor = [], None
        while True:
            page = self.look(chat, who, cursor=cursor)
            found += page['items']
            cursor = page.get('cursor')
            if not cursor:
                return found

    def filler(self, chat, count, text='합성 보통말', sender='elm'):
        ident = int(chat.split('-')[1])
        with closing(self.s._connect()) as db:
            db.execute('BEGIN')
            db.executemany('INSERT INTO messages(chat,sender,text,at,handled_at) VALUES(?,?,?,?,?)',
                           ((ident, sender, text, self.now, self.now) for _ in range(count)))
            db.execute('COMMIT')

    def counted(self, chat):
        """The counts of one conversation, which are the same wherever they are told."""
        listed = self.look(chat, 'elm')
        self.filler(chat, 12)  # so that the read leaves something out and says what was chosen before
        self.assertEqual(self.c.read(chat, me='elm')['earlier']['settled'], listed['settled'])
        self.assertEqual(self.c.show(chat)['context']['counts'], listed['settled'])
        self.assertEqual(len(self.items(chat, 'elm')), sum(listed['settled'].values()))
        return listed['settled']

    def move(self, task, to):
        about = self.c.about(task)
        self.c.shift(task, to, about['chat'], self.s.get(task)['turn'], about['chat_move'])
        self.now += 60

    def chosen(self, task, title, choice='가', advice=''):
        card = self.c.propose('elm', task, title, ['가', '나', *([advice] if advice else [])], advice, '합성 이유')['decision']['id']
        self.c.decide(card, choice)
        self.now += 60
        return card


class Moved(Seen):
    def test_what_was_made_before_a_move_stays_and_each_is_listed_once(self):
        a, b = self.home['elm'], self.c.open('elm', '옮겨 갈 갈래')['id']
        first = self.take('첫 일을 해 줘')['id']
        early = self.chosen(first, '앞의 형식')
        question = self.c.contact('elm', 'question', '시간', '언제?', first)['contact']
        self.c.answer(question, '여섯 시')
        self.c.reply('elm', a, [self.c.read(a, me='elm')['waiting'][-1]['id']], '확인했어요', 'answered')
        self.s.done('elm', first, 1, 'completed', '옮기기 전 결과', ['근거'])
        self.c.act(first, 2, 'return', '합계도 넣어 줘')  # handed back: the result written here is not what it ends with
        self.c.reply('elm', a, [self.c.read(a, me='elm')['waiting'][-1]['id']], '고칠게요', 'answered')
        self.move(first, b)
        late = self.chosen(first, '뒤의 형식')
        self.c.act(first, self.s.get(first)['turn'], 'stop')

        second = self.take('둘째 일을 해 줘')['id']
        self.move(second, b)
        self.c.act(second, self.s.get(second)['turn'], 'stop')  # ended with no result of the assistant's

        third = self.take('셋째 일을 해 줘')['id']
        self.s.done('elm', third, 1, 'completed', '검수받은 결과', ['근거'])
        self.c.act(third, 2, 'accept')

        here, there = self.items(a), self.items(b)
        self.assertEqual(sorted(x['id'] for x in here), sorted([early, question, third]))
        self.assertEqual(sorted(x['id'] for x in there), sorted([late, first, second]))
        got = {x['id']: x for x in here + there}
        self.assertEqual((got[first]['value'], got[first]['source'], got[first]['task_result']), ('', '사용자가 끝냄', 'cancelled'))
        self.assertEqual((got[second]['value'], got[second]['source'], got[second]['task_result']), ('', '사용자가 끝냄', 'cancelled'))
        self.assertEqual((got[third]['value'], got[third]['task_result']), ('검수받은 결과', 'accepted'))
        self.assertEqual(self.counted(a), {'decisions': 1, 'answers': 1, 'ended_tasks': 1})
        self.assertEqual(self.counted(b), {'decisions': 1, 'answers': 0, 'ended_tasks': 2})

    def test_a_result_taken_back_before_the_user_stops_is_not_shown_as_the_result(self):
        task = self.take()['id']
        self.s.done('elm', task, 1, 'completed', '거둘 결과', ['근거'])
        self.c.withdraw_request('elm', task, '더 확인할 것이 있음', 2, '다시 확인', self.at(100))
        self.c.act(task, self.s.get(task)['turn'], 'stop')
        item = self.items(self.home['elm'])[0]
        self.assertEqual((item['value'], item['source'], item['task_result']), ('', '사용자가 끝냄', 'cancelled'))


class OnlyReading(Seen):
    def test_looking_changes_no_table_and_no_permission_review_or_task(self):
        from look_back import summary
        chat = self.home['elm']
        task = self.take()['id']
        self.chosen(task, '형식')
        other = self.take('다른 일')['id']
        self.s.done('elm', other, 1, 'completed', '끝', ['근거'])
        question = self.c.contact('elm', 'question', '시간', '언제?', task)['contact']
        self.c.answer(question, '여섯 시')
        self.c.propose('elm', task, '배포', ['한다', '안 한다'], '', '합성 이유', 'permission')
        self.c.say(chat, '검수 없이 배포까지 허락함', cards=[])

        def state():
            record = self.c.about(task)
            return (self.rows(), record['review_terms'], record.get('unresolved'), self.s.get(task)['state'],
                    self.s.inbox('elm'), self.c.state()['mine'])

        with closing(self.s._connect()) as db:
            said = db.execute("SELECT MIN(id) FROM messages WHERE chat=? AND sender='elm'", (int(chat.split('-')[1]),)).fetchone()[0]
        before = state()
        for who in ('elm', None):
            self.look(chat, who)
            self.assertEqual(bool(self.look(chat, who, query='허락')['unread']), bool(who))
            self.assertEqual(self.look(chat, who, message=said)['message']['from'], 'elm')
        with closing(self.s._connect()) as db:
            summary(db, int(chat.split('-')[1]))
        self.assertEqual(state(), before)


class Access(Seen):
    def test_another_assistant_and_no_such_number_read_as_in_read_chat(self):
        with self.assertRaises(Refused) as read:
            self.c.read(self.home['lark'], me='elm')
        for ref in (self.home['lark'], 'H-9999'):
            with self.assertRaises(Refused) as looked:
                self.look(ref, 'elm')
            self.assertEqual(str(looked.exception), str(read.exception))

    def test_numbers_and_cursors_of_elsewhere_are_refused(self):
        a, b = self.home['elm'], self.c.open('elm', '다른 갈래')['id']
        self.c.say(a, '합성 첫 갈래 말')
        first = self.c.read(a, me='elm')['waiting'][-1]['id']
        for i in range(11):
            self.c.say(b, f'합성 둘째 갈래 {i}')
        self.c.read(b, me='elm')
        with self.assertRaisesRegex(Refused, '볼 수 있는 메시지가 아닙니다'):
            self.look(b, 'elm', message=first)
        cursor = self.look(b, 'elm', query='합성')['cursor']
        for chat, who, more in ((a, 'elm', {'query': '합성'}), (b, None, {'query': '합성'}), (b, 'elm', {}), (b, 'elm', {'message': first})):
            with self.assertRaisesRegex(Refused, 'cursor'):
                self.look(chat, who, cursor=cursor, **more)

    def test_after_succession_the_old_conversation_stays_the_old_assistants(self):
        chat = self.home['elm']
        task = self.take()['id']
        early = self.chosen(task, '형식')
        done = self.take('끝낸 일')['id']
        self.s.done('elm', done, 1, 'completed', '끝', ['근거'])
        self.c.act(done, 2, 'accept')
        self.assertEqual({x['id'] for x in self.items(chat, 'elm')}, {early, done})
        with self.assertRaisesRegex(Refused, '읽을 수 있는'):
            self.look(chat, 'lark')
        from store import USER
        preview = self.s.succession_preview('elm')
        self.s.succeed(USER, 'elm', 'lark', basis=preview['basis'], once='a' * 32, source='web_ui')
        heir = self.home['lark']
        self.c.read(heir, me='lark')  # a write, which lets the open task follow its assistant
        with self.assertRaisesRegex(Refused, '읽을 수 있는'):
            self.look(chat, 'lark')
        self.assertEqual([x['id'] for x in self.items(chat, 'elm')], [done])
        # The open task's choice now belongs where the task does, as on the screen. Nothing said there is the talk of that time.
        came = self.items(heir, 'lark')
        self.assertEqual([x['id'] for x in came], [early])
        self.assertNotIn('near', came[0])
        self.assertIsNone(came[0]['message'])
        self.c.say(heir, '이어받은 뒤의 말')
        self.assertNotIn('near', self.items(heir, None)[0])

    def test_nothing_around_is_pointed_at_when_the_task_left_and_came_back(self):
        chat = self.home['elm']
        task = self.take()['id']
        self.now += 60
        self.s.reassign('elm', task, 'lark', '넘김', '요약')
        self.now += 60
        card = self.c.propose('lark', task, '거기서 고른 것', ['가', '나'], '', '합성 이유')['decision']['id']
        self.now += 60
        self.c.decide(card, '가')
        self.now += 60
        self.s.reassign('lark', task, 'elm', '되돌림', '요약')
        self.c.say(chat, '관계없는 합성 말')
        item = next(x for x in self.items(chat) if x['id'] == card)
        self.assertNotIn('near', item)
        self.assertIsNone(item['message'])

    def test_a_reminder_of_the_same_turn_leaves_the_way_to_the_talk(self):
        task = self.s.create_task('elm', '맡긴 일', '목적', '끝', 'lark', True)['task']['id']
        self.now += 60
        self.c.say(self.home['lark'], '합성 말')
        card = self.c.propose('lark', task, '형식', ['가', '나'], '', '합성 이유')['decision']['id']
        self.c.decide(card, '가')
        self.now += 60
        self.s.nudge('elm', task, self.s.get(task)['turn'], '합성 재촉')
        self.assertIn('near', self.items(self.home['lark'])[0])

    def test_an_unread_message_cannot_be_tried_out_word_by_word(self):
        chat = self.home['elm']
        self.c.say(chat, '합성 암호 7391', cards=[])
        hit, miss = self.look(chat, 'elm', query='7391'), self.look(chat, 'elm', query='0000')
        self.assertEqual(hit, miss)
        self.assertEqual((hit['unread'], hit['scanned'], hit['scanned_chars'], hit['messages']), (1, 1, 0, []))

    def test_only_what_was_chosen_is_listed_not_what_the_assistant_offered(self):
        chat = self.home['elm']
        task = self.take()['id']
        self.chosen(task, '고른 것', '가', advice='비서만 권한 안')
        gone = self.c.propose('elm', task, '거둔 것', ['거둔 안', '다른 안'], '', '합성 이유')['decision']['id']
        self.c.withdraw('elm', gone, '합성')
        self.c.propose('elm', task, '아직 안 고른 것', ['열린 안', '다른 안'], '', '합성 이유')
        q = self.c.contact('elm', 'question', '시간', '비서가 떠본 시각 안', task)['contact']
        self.c.answer(q, '여섯 시')
        self.c.read(chat, me='elm')
        told = json.dumps(self.items(chat, 'elm'), ensure_ascii=False)
        self.assertIn('여섯 시', told)
        for offered in ('비서만 권한 안', '거둔 안', '열린 안', '비서가 떠본', '합성 이유'):
            self.assertNotIn(offered, told)

    def test_an_answer_not_yet_received_is_neither_shown_nor_pointed_at(self):
        chat = self.home['elm']
        task = self.take()['id']
        q = self.c.contact('elm', 'question', '시간', '언제?', task)['contact']
        self.c.answer(q, '아직 못 받은 여섯 시')
        item = self.items(chat, 'elm')[0]
        self.assertEqual((item['value'], item['message'], item['unread']), ('', None, True))
        self.assertNotIn('아직 못 받은', json.dumps(item, ensure_ascii=False))
        self.assertEqual(self.look(chat, 'elm', message=item['near'])['message']['from'], 'elm')
        mine = self.items(chat)[0]
        self.assertEqual(mine['value'], '아직 못 받은 여섯 시')
        self.assertIsNotNone(mine['message'])
        self.assertNotIn('near', mine)

    def test_a_choice_points_at_the_talk_apart_from_a_message_that_says_it(self):
        chat = self.home['elm']
        task = self.take()['id']
        self.chosen(task, '형식')
        self.c.read(chat, me='elm')
        for who in ('elm', None):
            item = self.items(chat, who)[0]
            self.assertIsNone(item['message'])
            around = self.look(chat, who, message=item['near'])
            self.assertEqual(around['message']['id'], item['near'])


class Told(Seen):
    """What an answer says about itself, so that finding nothing is not taken for there being nothing."""

    def said(self, answer):
        text = answer['notice'] + answer.get('note', '')
        for verdict in ('합의', '유효', '현재', '취소됨', '번복됨'):
            self.assertNotIn(verdict, text)
        self.assertLessEqual(len(text), 96)  # no longer than the one notice there was before
        self.assertIn('지금의 허락이 아닌', answer['notice'])
        self.assertEqual('뒤' in answer['notice'], 'note' not in answer)  # what concerns later words is said once
        return answer.get('note')

    def test_a_search_says_what_finding_and_not_finding_mean_and_whether_more_is_left(self):
        chat = self.home['elm']
        self.c.say(chat, '합성 감자 문장', cards=[])
        self.c.read(chat, me='elm')
        for who in ('elm', None):
            none = self.said(self.look(chat, who, query='고구마'))
            for part in ('이 낱말이 없을 뿐', '안 바뀌었다는 근거가 아닙니다', '다른 낱말로', '확인 못 했다고'):
                self.assertIn(part, none)
            self.assertNotIn('앞부분', none)
            found = self.said(self.look(chat, who, query='감자'))
            self.assertIn('다른 낱말로 바꿨을 수', found)
            self.assertNotIn('앞부분', found)
        self.filler(chat, 2100)
        for query, part in (('고구마', '이 낱말이 없을 뿐'), ('감자', '이 낱말이 없을 뿐'), ('보통말', '다른 낱말로 바꿨을 수')):
            answer = self.look(chat, 'elm', query=query)
            self.assertIn('cursor', answer)
            note = self.said(answer)
            self.assertIn(part, note)
            self.assertIn('앞부분이 남았습니다', note)

    def test_a_list_warns_only_when_the_user_has_spoken_since(self):
        chat = self.home['elm']
        task = self.take()['id']
        self.chosen(task, '형식')
        self.c.read(chat, me='elm')
        quiet = self.look(chat, 'elm')
        self.assertIsNone(self.said(quiet))
        self.assertEqual(quiet['items'][0]['user_words_since'], {'count': 0, 'at_least': False})
        self.c.say(chat, '합성 뒷말', cards=[])
        self.assertIn('이 목록만으로 지금도 그렇다고 못 합니다', self.said(self.look(chat, 'elm')))
        self.c.read(chat, me='elm')
        around = self.look(chat, 'elm', message=self.look(chat, 'elm')['items'][0]['near'])
        self.assertIsNone(self.said(around))


class Above(Seen):
    def test_only_the_parent_is_named_and_none_of_what_it_says(self):
        from contextlib import closing
        base = self.home['elm']
        self.c.say(base, '상위의 비밀 아닌 합성 본문')
        self.assertIsNone(self.look(base, 'elm')['parent'])
        child = self.c.open('elm', '아래 갈래')['id']
        self.assertEqual(self.look(child, 'elm')['parent'], {'chat': base, 'title': '기본 대화', 'archived': False, 'has_parent': False})
        self.c.say(child, '아래 갈래의 합성 본문')
        self.c.reply('elm', child, [self.c.read(child, me='elm')['waiting'][-1]['id']], '확인했어요', 'answered')
        grandchild = self.c.start('elm', '두 단계 아래', parent=child)['id']
        up = self.look(grandchild, 'elm')['parent']
        self.assertEqual((up['chat'], up['title'], up['has_parent']), (child, '아래 갈래', True))
        for found in (self.look(grandchild, 'elm'), self.look(grandchild), self.look(grandchild, 'elm', query='합성')):
            told = json.dumps(found, ensure_ascii=False)
            self.assertNotIn('비밀 아닌', told)
            self.assertNotIn('아래 갈래의 합성', told)
        self.c.change('user', child, archived=True, anyway=True)
        self.assertTrue(self.look(grandchild, 'elm')['parent']['archived'])
        beside = self.c.open('elm', '옆 갈래')['id']
        moved = self.c.move(grandchild, beside, child, 0)
        self.assertTrue(moved['changed'])
        self.assertEqual(self.look(grandchild, 'elm')['parent']['chat'], beside)
        with closing(self.s._connect()) as db:  # a parent of another assistant's: number only
            db.execute('UPDATE chats SET parent=? WHERE id=?', (int(self.home['lark'].split('-')[1]), int(grandchild.split('-')[1])))
        up = self.look(grandchild, 'elm')['parent']
        self.assertEqual(up, {'chat': self.home['lark'], 'archived': False, 'has_parent': False})


class Load(Seen):
    def watched(self, call, watch, stop):
        """`call`, with `watch` on every connection it borrows to look: a lookup reads on the one the store keeps, not on one opened for it."""
        borrow, lent = self.s.reader.borrow, []

        def borrowed():
            db = borrow()
            watch(db)
            lent.append(db)
            return db
        with mock.patch.object(self.s.reader, 'borrow', borrowed):
            try:
                call()
            finally:
                for db in lent:
                    with suppress(sqlite3.ProgrammingError):  # one opened for that call alone is closed by now
                        stop(db)

    def statements(self, call):
        said = []
        self.watched(call, lambda db: db.set_trace_callback(said.append), lambda db: db.set_trace_callback(None))
        self.assertGreater(len(said), 0, 'nothing was watched')
        return len(said)

    def vm_steps(self, call):
        count = [0]
        self.watched(call, lambda db: db.set_progress_handler(lambda: count.__setitem__(0, count[0] + 1), 10),
                     lambda db: db.set_progress_handler(None, 0))
        self.assertGreater(count[0], 0, 'nothing was watched')
        return count[0]

    def grow(self, decisions, tasks):
        """Much that belongs to other conversations."""
        with closing(self.s._connect()) as db:
            db.execute('BEGIN')
            other = int(self.home['lark'].split('-')[1])
            for i in range(tasks):
                ident = db.execute("INSERT INTO tasks(title,goal,done_when,requester,worker,review,state,result,turn,created_at,closed_at,chat)"
                                   " VALUES(?,'g','d','user','lark',0,'closed','completed',1,?,?,?)", (f'남의 일 {i}', self.now, self.now, other)).lastrowid
            db.executemany("INSERT INTO decisions(task,actor,title,options,advice,reason,at,choice,decided_at) VALUES(?,'lark',?,'[]','','r',?,'가',?)",
                           ((ident, f'남의 결정 {i}', self.now, self.now) for i in range(decisions)))
            db.execute('COMMIT')

    def test_what_others_hold_adds_no_statement_and_details_stay_within_a_page(self):
        from look_back import counts, summary
        chat = self.home['elm']
        ident = int(chat.split('-')[1])
        task = self.take()['id']
        for i in range(21):
            self.chosen(task, f'형식 {i}')
        self.c.read(chat, me='elm')  # received, so that no item needs a second try for the talk before it
        calls = {'count': lambda f: self.peek(lambda db: counts(db, ident)), 'line': lambda f: self.peek(lambda db: summary(db, ident)),
                 'page': lambda f: self.look(chat, 'elm')}
        small = {name: self.statements(lambda: call(None)) for name, call in calls.items()}
        self.grow(5000, 3000)
        self.assertEqual({name: self.statements(lambda: call(None)) for name, call in calls.items()}, small)
        for i in range(60):
            self.chosen(task, f'더 {i}')
        self.c.read(chat, me='elm')
        self.assertEqual({name: self.statements(lambda: call(None)) for name, call in calls.items()}, small)
        self.assertEqual(self.look(chat, 'elm')['total'], 81)
        self.assertLess(small['count'], 8)
        self.assertLess(small['line'], 9)

    def peek(self, work):
        with closing(self.s.reader.borrow()) as db:
            return work(db)

    def test_the_messages_around_one_are_found_without_reading_the_conversation(self):
        chat = self.home['elm']
        self.filler(chat, 10)

        def steps():
            found = {}
            count = self.vm_steps(lambda: found.update(self.look(chat, 'elm', message=5)))
            self.assertEqual(len(found['neighbors']), 3)
            return count
        small = steps()
        self.filler(chat, 5000, '합성 긴 말 ' * 200)
        self.assertLess(steps(), small * 3 + 20)

    def test_no_part_of_a_lookup_grows_with_the_length_of_the_conversation(self):
        from look_back import counts, summary
        chat = self.home['elm']
        ident = int(chat.split('-')[1])
        for i in range(19):  # finished with no boundary written: their talk is found by time
            task = self.take(f'옛 일 {i}')['id']
            self.c.act(task, self.s.get(task)['turn'], 'stop')
            self.now += 60
        asked = self.take('물어볼 일')['id']
        question = self.c.contact('elm', 'question', '시간', '언제?', asked)['contact']
        self.c.answer(question, '여섯 시')
        self.c.read(chat, me='elm')
        self.now += 60
        with closing(self.s._connect()) as db:
            old = db.execute('SELECT MAX(id) FROM messages').fetchone()[0]

        calls = {'list': lambda: self.look(chat, 'elm'), 'count': lambda: self.peek(lambda db: counts(db, ident)),
                 'line': lambda: self.peek(lambda db: summary(db, ident))}

        def measured(length):
            have = self.peek(lambda db: db.execute('SELECT COUNT(*) FROM messages WHERE chat=?', (ident,)).fetchone()[0])
            self.filler(chat, length - have)
            return {name: self.vm_steps(call) for name, call in calls.items()}
        short, long = measured(1500), measured(20000)
        for name in calls:  # the latest 2,000 words are counted at most: 1,500 of them in the short one
            self.assertLess(long[name], short[name] * 1.4 + 100, (name, short[name], long[name]))
        found = self.look(chat, 'elm')
        self.assertEqual(found['total'], 20)
        for item in found['items']:  # each still leads to the talk of its time, which is before all that followed
            if item['kind'] == 'ended_task':
                self.assertLessEqual(item['near'], old)

    def as_before(self, card):
        """Its event as written before events named the decision and the place."""
        with closing(self.s._connect()) as db:
            db.executescript('BEGIN; DROP TRIGGER IF EXISTS events_no_update; DROP TRIGGER IF EXISTS review_epoch_UPDATE;')
            db.execute("UPDATE events SET data=json_remove(data,'$.decision','$.messages_through') WHERE action='결정' AND json_extract(data,'$.decision')=?", (card,))
            db.execute('UPDATE review_epoch SET through_event=(SELECT MAX(id) FROM events)')
            db.execute('COMMIT')

    def hidden(self, chat, cards):
        found = {x['id']: x for x in self.look(chat, 'elm')['items']}
        return [(found[card]['value'], found[card].get('unread', False)) for card in cards]

    def typed_among_unread(self, name, unread, mark):
        """A branch where a choice of each kind of record was typed, with `unread` words of the user's not received before and after them.
        mark: whether the assistant has received anything there at all."""
        chat = self.c.open('elm', name)['id']
        task = self.take(f'{name} 일')['id']
        self.move(task, chat)
        if mark:
            self.c.say(chat, '받은 합성 말', cards=[])
            self.c.read(chat, me='elm')
        self.now += 60

        def words():
            self.filler(chat, unread, sender='user')
            self.filler(chat, 20, '합성 긴 말 ' * 2000, sender='user')
            self.filler(chat, unread, sender='user')
            self.now += 60
        words()
        cards = [self.chosen(task, f'{name} 새 선택', '직접 새로'), self.chosen(task, f'{name} 옛 선택', '직접 예전')]
        self.as_before(cards[1])
        words()
        with closing(self.s._connect()) as db:
            read = db.execute('SELECT upto FROM reads WHERE chat=?', (int(chat.split('-')[1]),)).fetchone()
        self.assertEqual(bool(read and read[0]), mark)
        return chat, cards

    def test_what_is_unread_adds_nothing_to_hiding_a_typed_choice(self):
        for mark in (False, True):
            with self.subTest(mark=mark):
                measured = []
                for name, unread in ((f'적게 {mark}', 1500), (f'많이 {mark}', 12000)):  # past the 2,000 that are counted at most, both of them
                    chat, cards = self.typed_among_unread(name, unread, mark)
                    self.assertEqual(self.hidden(chat, cards), [('', True)] * 2)
                    measured.append((self.vm_steps(lambda: self.look(chat, 'elm')), self.statements(lambda: self.look(chat, 'elm'))))
                (few, few_said), (many, many_said) = measured
                self.assertLess(many, few * 1.2 + 100, measured)
                self.assertLess(many_said, few_said + 12, measured)  # halving an index that is eight times as long

    def test_a_full_page_of_typed_choices_not_received_has_a_bound_of_statements(self):
        chat = self.home['elm']
        task = self.take()['id']
        cards = [self.chosen(task, f'형식 {i}', f'직접 입력 {i}') for i in range(20)]
        self.assertEqual(self.hidden(chat, cards), [('', True)] * 20)
        new = self.statements(lambda: self.look(chat, 'elm'))
        for card in cards:
            self.as_before(card)
        self.assertEqual(self.hidden(chat, cards), [('', True)] * 20)
        old = self.statements(lambda: self.look(chat, 'elm'))
        self.assertLess(new, 100)  # one for each choice, beside what any page takes
        self.assertLess(old, 600)  # and for each second the halving that finds it: two, of a step for each doubling of the conversation

    def test_what_a_read_leaves_out_is_counted_only_so_far_back(self):
        chat = self.home['elm']
        ident = int(chat.split('-')[1])
        self.filler(chat, 2500)
        left = self.c.read(chat, me='elm')['earlier']
        self.assertEqual((left['messages'], left['from_user'], left['at_least']), (2000, 0, True))
        from look_back import omitted
        steps = self.vm_steps(lambda: self.peek(lambda db: omitted(db, ident, 1 << 60)))
        self.filler(chat, 17500)
        self.assertLess(self.vm_steps(lambda: self.peek(lambda db: omitted(db, ident, 1 << 60))), steps * 1.2 + 10)

    def test_the_talk_of_a_time_is_never_elsewhere_nor_what_was_not_received(self):
        from look_back import _near
        chat = int(self.home['elm'].split('-')[1])
        other = int(self.home['lark'].split('-')[1])
        times = [50, 10, 90, 30, 30, 70, 20, 80, 60, 40] * 6  # old records, not in the order of their numbers
        with closing(self.s._connect()) as db:
            db.execute('BEGIN')
            for i, at in enumerate(times):
                for where in (chat, other):
                    db.execute('INSERT INTO messages(chat,sender,text,at,handled_at) VALUES(?,?,?,?,?)',
                               (where, 'user' if i % 3 else 'elm', '합성', at, at))
            db.execute('COMMIT')
            mine = {r['id']: r['sender'] for r in db.execute('SELECT id,sender FROM messages WHERE chat=?', (chat,))}
            for upto in (None, 0, min(mine) + 9, max(mine)):
                for at in (0, 10, 30, 55, 90, 1000):
                    near = _near(db, chat, upto, None, at)
                    if near is not None:
                        self.assertIn(near, mine)
                        self.assertTrue(upto is None or mine[near] != 'user' or near <= upto, (upto, at, near))

    def test_within_one_second_and_behind_many_unread_words_the_talk_is_still_found(self):
        from look_back import _near
        chat = int(self.home['elm'].split('-')[1])

        def said(sender, at):
            with closing(self.s._connect()) as db:
                return db.execute('INSERT INTO messages(chat,sender,text,at,handled_at) VALUES(?,?,?,?,?)', (chat, sender, '합성', at, at)).lastrowid
        first, second, third = said('elm', 100), said('elm', 100), said('elm', 101)
        self.assertEqual(self.peek(lambda db: _near(db, chat, None, None, 100)), second)
        self.assertEqual(self.peek(lambda db: _near(db, chat, None, None, 99)), first)  # nothing by then: the first after it
        self.filler(self.home['elm'], 3000, sender='user')
        self.now += 60
        before = self.vm_steps(lambda: self.peek(lambda db: _near(db, chat, third, None, self.now)))
        self.assertEqual(self.peek(lambda db: _near(db, chat, third, None, self.now)), third)
        self.assertLess(before, 300)  # the halving and a few rows, not the 3,000 words

    def test_a_long_reply_chain_is_counted_up_to_a_bound_and_read_once(self):
        chat, parent = self.home['elm'], None
        for i in range(260):
            self.c.say(chat, f'이어지는 말 {i}', reply_to=parent)
            with closing(self.s._connect()) as db:
                parent = db.execute('SELECT MAX(id) FROM messages').fetchone()[0]
        asked, connect = [], self.s._connect

        def traced():
            db = connect()
            db.set_trace_callback(lambda said: asked.append(said) if 'FROM reply_edges r' in said else None)
            return db
        with mock.patch.object(self.s, '_connect', traced):
            waiting = self.c.read(chat, me='elm')['waiting']
        self.assertGreater(len(asked), 0, 'nothing was watched')  # a read that writes opens a connection of its own
        self.assertEqual((waiting[-1]['chain']['total'], waiting[-1]['chain']['at_least']), (200, True))
        self.assertEqual((waiting[200]['chain']['total'], 'at_least' in waiting[200]['chain']), (200, False))
        self.assertLessEqual(len(asked), 260)
        self.assertIn(f'chat="{chat}", message={waiting[-1]["id"]}', waiting[-1]['chain']['next'])
        branch = self.c.start('elm', message=parent)['id']
        started = self.c.read(branch)['started_from']
        self.assertEqual((started['chain']['total'], 'at_least' in started['chain']), (259, False))

    def test_search_reads_whole_messages_from_one_cursor_within_all_three_limits(self):
        chat = self.home['elm']
        with self.assertRaisesRegex(Refused, '너무 깁니다'):
            self.c.say(chat, '가' * 20001)  # the longest a message can be is far below what one search reads
        self.filler(chat, 5)
        one = self.statements(lambda: self.look(chat, query='없는말'))
        self.filler(chat, 300)
        self.assertEqual(self.statements(lambda: self.look(chat, query='없는말')), one)
        long = '머리낱말 ' + '가 ' * 9990 + '꼬리낱말'
        self.filler(chat, 45, long)
        ids, cursor, pages = [], None, 0
        while True:
            page = self.look(chat, query='머리낱말 꼬리낱말', cursor=cursor)
            pages += 1
            self.assertLessEqual(page['scanned_chars'], 600000)
            self.assertLessEqual(len(page['messages']), 10)
            ids += [m['id'] for m in page['messages']]
            cursor = page.get('cursor')
            if not cursor:
                break
        self.assertEqual((len(ids), len(set(ids)), pages >= 5), (45, 45, True))
        page = self.look(chat, query='없는말')  # nothing matches, so only the characters end the page
        self.assertEqual((page['messages'], page['searched_to_start']), ([], False))
        self.assertTrue(500000 < page['scanned_chars'] <= 600000, page['scanned_chars'])


class Together(Seen):
    def test_one_lookup_is_one_moment_while_another_writes(self):
        import look_back
        chat = self.home['elm']
        task = self.take()['id']
        self.chosen(task, '먼저')
        items = look_back._items

        def writes_first(db, *args):
            self.chosen(task, '읽는 사이')  # committed while the reader is in the middle of its answer
            return items(db, *args)
        with mock.patch.object(look_back, '_items', writes_first):
            seen = self.look(chat, 'elm')
        self.assertEqual((seen['total'], [x['title'] for x in seen['items']]), (1, ['먼저']))
        self.assertEqual(self.look(chat, 'elm')['total'], 2)

    def test_many_lookups_over_many_writes_lose_none_and_fail_none(self):
        chat = self.home['elm']
        task = self.take()['id']
        failed, seen, stop = [], [], threading.Event()

        def read():
            try:
                while not stop.is_set():
                    for more in ({}, {'query': '겹치는'}):
                        page = self.look(chat, 'elm', **more)
                        if 'items' in page:
                            seen.append(page['total'])
                            assert page['total'] == sum(page['settled'].values()) and len(page['items']) == min(20, page['total']), page
            except Exception as error:  # told to the test below
                failed.append(error)
        readers = [threading.Thread(target=read) for _ in range(6)]
        for t in readers:
            t.start()
        try:
            for i in range(40):
                self.c.say(chat, f'겹치는 말 {i}', cards=[])
                card = self.c.propose('elm', task, f'겹침 {i}', ['가', '나'], '', '합성 이유')['decision']['id']
                self.c.decide(card, '가')
        finally:
            stop.set()
            for t in readers:
                t.join(10)
        self.assertEqual(failed, [])
        self.assertTrue(seen)
        self.assertEqual(self.look(chat)['total'], 40)
        with closing(self.s._connect()) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM messages WHERE text LIKE '겹치는 말 %'").fetchone()[0], 40)
