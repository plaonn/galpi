"""Synthetic checks for conversation history discovery."""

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
