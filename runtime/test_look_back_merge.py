"""Synthetic integration boundaries against the main branch."""
from contextlib import closing
import json
from test_permission_effects import Permissions
from look_back import lookup, _handed, _button_lines, _ends, _last_by
from test_purpose import Branching

class HistoryIntegration(Permissions):
    def test_permission_effect_and_button_is_not_own_words(self):
        t = self.work()
        d = self.decision(t, options=['멈춤', '진행'], effects=['grant', 'deny'])
        self.c.decide(d, '진행')
        q = self.question(t)
        self.c.answer(q, effect='deny')
        with closing(self.s._connect()) as db:
            before = list(db.iterdump())
            row = db.execute("SELECT * FROM messages WHERE contact=? AND sender='user' ORDER BY id DESC LIMIT 1", (int(q[2:]),)).fetchone()
            self.assertEqual(self.c._written(db, row), 'answered')
            rows = db.execute("SELECT *, substr(text,1,1400) said FROM messages WHERE chat=? AND sender='user'", (int(self.h[2:]),)).fetchall()
            self.assertEqual(_button_lines(db, rows), {m['id'] for m in rows if self.c._written(db, m)})
        items = {x['id']: x for x in lookup(self.s, self.h)['items']}
        self.assertEqual(items[d]['effect'], 'deny')
        self.assertEqual(items[q]['effect'], 'deny')
        self.assertIsNone(items[q]['message'])
        self.assertEqual(items[d]['user_words_since']['count'], 0)
        with closing(self.s._connect()) as db:
            self.assertEqual(list(db.iterdump()), before)

    def test_button_answer_is_not_a_later_user_word(self):
        t = self.work()
        d = self.decision(t)
        self.c.decide(d, '지금 공개')
        q = self.question(t)
        self.c.answer(q, effect='deny')
        items = {x['id']: x for x in lookup(self.s, self.h)['items']}
        self.assertEqual(items[d]['user_words_since']['count'], 0)
        self.assertIsNone(items[q]['message'])

    def test_unreceived_permission_answer_does_not_expose_effect(self):
        t = self.work()
        q = self.question(t)
        self.c.answer(q, effect='deny')
        item = next(x for x in lookup(self.s, self.h, 'elm')['items'] if x['id'] == q)
        self.assertTrue(item['unread'])
        self.assertEqual((item['value'], item['effect']), ('', None))
        self.c.read(self.h, me='elm')
        item = next(x for x in lookup(self.s, self.h, 'elm')['items'] if x['id'] == q)
        self.assertEqual(item['effect'], 'deny')

    def test_unreceived_free_text_decision_is_not_exposed(self):
        t = self.work()
        d = self.decision(t, effects=None, options=['가', '나'], title='합성 선택', kind='choice')
        self.c.decide(d, '직접 적은 합성 선택')
        item = next(x for x in lookup(self.s, self.h, 'elm')['items'] if x['id'] == d)
        self.assertEqual((item['value'], item['unread']), ('', True))
        self.assertEqual(next(x for x in lookup(self.s, self.h)['items'] if x['id'] == d)['value'], '직접 적은 합성 선택')
        self.c.read(self.h, me='elm')
        item = next(x for x in lookup(self.s, self.h, 'elm')['items'] if x['id'] == d)
        self.assertEqual(item['value'], '직접 적은 합성 선택')
        self.assertNotIn('unread', item)

    def test_legacy_decision_without_id_hides_unreceived_free_text(self):
        t = self.work()
        d = self.decision(t, effects=None, options=['가', '나'], title='옛 합성 선택', kind='choice')
        self.c.decide(d, '옛 직접 입력')
        with closing(self.s._connect()) as db:
            db.execute('DROP TRIGGER events_no_update')
            db.execute("UPDATE events SET data=json_remove(data,'$.decision','$.messages_through') WHERE ref=? AND action='결정'", (t,))
            db.execute('DROP TRIGGER review_epoch_UPDATE')
            db.execute('UPDATE review_epoch SET through_event=(SELECT MAX(id) FROM events)')
            db.commit()
        item = next(x for x in lookup(self.s, self.h, 'elm')['items'] if x['id'] == d)
        self.assertEqual((item['value'], item['unread']), ('', True))
        self.c.read(self.h, me='elm')
        item = next(x for x in lookup(self.s, self.h, 'elm')['items'] if x['id'] == d)
        self.assertEqual(item['value'], '옛 직접 입력')
        self.assertNotIn('unread', item)

    def test_succession_shows_choice_without_exposing_old_conversation(self):
        from store import USER, Refused
        t = self.work()
        d = self.decision(t, effects=None, options=['가', '나'], title='승계 선택', kind='choice')
        self.c.decide(d, '합성 직접 선택')
        self.c.read(self.h, me='elm')
        preview = self.s.succession_preview('elm')
        self.s.succeed(USER, 'elm', 'lark', basis=preview['basis'], once='b' * 32, source='web_ui')
        heir = self.home['lark']
        read = self.c.read(heir, me='lark')
        self.assertEqual(self.s.get(t)['worker'], 'lark')
        task = next(x for x in read['tasks'] if x['id'] == t)
        self.assertEqual(next(x for x in task['decisions'] if x['id'] == d)['choice'], '합성 직접 선택')
        self.assertEqual(next(x for x in self.c.about(t)['decisions'] if x['id'] == d)['choice'], '합성 직접 선택')
        item = next(x for x in lookup(self.s, heir, 'lark')['items'] if x['id'] == d)
        self.assertEqual(item['value'], '합성 직접 선택')
        self.assertNotIn('unread', item)
        with self.assertRaises(Refused):
            lookup(self.s, self.h, 'lark')

    def typed(self, title, old):
        """A choice typed by the user and not yet received -> (the decision, the number of its notice, how the assistant sees it).
        old: its event as written before events named the decision and the place."""
        t = self.work(title)
        d = self.decision(t, effects=None, options=['가', '나'], title=title, kind='choice')
        self.c.decide(d, '직접 입력')
        with closing(self.s._connect()) as db:
            notice = db.execute('SELECT MAX(id) FROM messages').fetchone()[0]
            if old:
                db.executescript('BEGIN; DROP TRIGGER IF EXISTS events_no_update; DROP TRIGGER IF EXISTS review_epoch_UPDATE;')
                db.execute("UPDATE events SET data=json_remove(data,'$.decision','$.messages_through') WHERE ref=? AND action='결정'", (t,))
                db.execute('UPDATE review_epoch SET through_event=(SELECT MAX(id) FROM events)')
                db.execute('COMMIT')

        def seen():
            item = next(x for x in lookup(self.s, self.h, 'elm')['items'] if x['id'] == d)
            return item['value'], item.get('unread', False)
        return d, notice, seen

    def rewritten(self, ident, column, value):
        """Writes `value` there and returns what was there."""
        with closing(self.s._connect()) as db:
            was = db.execute(f'SELECT {column} FROM messages WHERE id=?', (ident,)).fetchone()[0]
            db.execute(f'UPDATE messages SET {column}=? WHERE id=?', (value, ident))
        return was

    def test_only_the_users_unread_notice_of_that_second_hides_a_choice(self):
        for old in (False, True):
            with self.subTest(old=old):
                other = int(self.work(f'다른 일 {old}')[2:])  # made first: making it reads the conversation
                _, notice, seen = self.typed(f'합성 선택 {old}', old)
                self.assertEqual(seen(), ('', True))
                with closing(self.s._connect()) as db:
                    at, words = db.execute('SELECT at,text FROM messages WHERE id=?', (notice,)).fetchone()
                for column, value in (('sender', 'elm'), ('at', at + 1), ('text', words + ' 다른 말')):
                    was = self.rewritten(notice, column, value)
                    self.assertEqual(seen(), ('직접 입력', False), column)
                    self.rewritten(notice, column, was)
                    self.assertEqual(seen(), ('', True), column)
                self.rewritten(notice, 'task', other)  # which task it is of does not tell
                self.assertEqual(seen(), ('', True))
                self.c.read(self.h, me='elm')
                self.assertEqual(seen(), ('직접 입력', False))
                self.now += 60

    def test_the_same_line_of_that_second_is_taken_for_the_notice_only_where_the_record_names_no_place(self):
        for old in (False, True):
            with self.subTest(old=old):
                _, notice, seen = self.typed(f'합성 선택 {old}', old)
                self.c.read(self.h, me='elm')
                with closing(self.s._connect()) as db:
                    db.execute('INSERT INTO messages(chat,sender,text,at,task) SELECT chat,sender,text,at,task FROM messages WHERE id=?', (notice,))
                self.assertEqual(seen(), ('', True) if old else ('직접 입력', False))
                self.c.read(self.h, me='elm')
                self.assertEqual(seen(), ('직접 입력', False))
                self.now += 60

    def test_where_no_place_is_named_the_read_mark_and_the_second_still_count(self):
        _, notice, seen = self.typed('합성 선택', True)
        with closing(self.s._connect()) as db:
            chat, at, words = db.execute('SELECT chat,at,text FROM messages WHERE id=?', (notice,)).fetchone()

        def said(text, second):
            with closing(self.s._connect()) as db:
                return db.execute("INSERT INTO messages(chat,sender,text,at) VALUES(?,'user',?,?)", (chat, text, second)).lastrowid

        self.c.read(self.h, me='elm')
        said('같은 초의 다른 합성 말', at)  # something of that second is unread, the notice itself is not
        self.assertEqual(seen(), ('직접 입력', False))
        # The same words of a later second among the numbers of this one, as when seconds are out of order: not the notice.
        later = said(words, at + 1)
        with closing(self.s._connect()) as db:
            for _ in range(8):
                said('같은 초의 합성 말', at)
                if _last_by(db, chat, at) > later:
                    break
            self.assertGreater(_last_by(db, chat, at), later)
        self.assertEqual(seen(), ('직접 입력', False))

    def test_a_notice_saved_after_words_of_a_later_second_is_still_hidden(self):
        """A write takes its second before its turn to write, so another of a later second can be saved first and have the smaller number."""
        t = self.work()
        d = self.decision(t, effects=None, options=['가', '나'], title='합성 선택', kind='choice')
        self.c.say(self.h, '받은 합성 말', cards=[])
        self.c.read(self.h, me='elm')
        clock, second = self.s.clock, self.now

        def another_is_saved_first():
            self.s.clock = lambda: second + 1
            self.c.say(self.h, '그 사이 저장된 합성 말', cards=[])
            self.s.clock = lambda: second
            return second
        self.s.clock = another_is_saved_first
        try:
            self.c.decide(d, '직접 입력')
        finally:
            self.s.clock = clock

        def seen():
            item = next(x for x in lookup(self.s, self.h, 'elm')['items'] if x['id'] == d)
            return item['value'], item.get('unread', False)
        self.assertEqual(seen(), ('', True))
        self.c.read(self.h, me='elm')
        self.assertEqual(seen(), ('직접 입력', False))

    def test_a_notice_made_into_work_before_it_was_received_still_hides_the_choice(self):
        t = self.work()
        d = self.decision(t, effects=None, options=['가', '나'], title='합성 선택', kind='choice')
        self.c.decide(d, '직접 입력')
        notice = self.c.show(self.h)['messages'][-1]
        self.assertEqual(notice['text'], '‘합성 선택’은(는) 이렇게 정했어: 직접 입력')
        made = self.c.give_message(notice['id'])['task']  # ‘작업으로 맡기기’ on the screen
        self.assertNotEqual(made, t)
        item = next(x for x in lookup(self.s, self.h, 'elm')['items'] if x['id'] == d)
        self.assertEqual((item['value'], item.get('unread', False)), ('', True))
        self.c.say(self.h, '이어지는 합성 말', cards=[])
        self.c.read(self.h, me='elm')
        item = next(x for x in lookup(self.s, self.h, 'elm')['items'] if x['id'] == d)
        self.assertEqual((item['value'], item.get('unread', False)), ('직접 입력', False))

    def test_requester_only_succession_does_not_hide_talk(self):
        t = self.work()
        with closing(self.s._connect()) as db:
            db.execute("INSERT INTO events(at,actor,ref,action,turn,data) VALUES(?,?,?,?,?,?)", (self.now, 'user', t, '승계', 1, json.dumps({'requester_only': True})))
            db.commit()
            self.assertEqual(_handed(db, int(self.h[2:]), {t}), {})

    def test_effects_are_taken_only_from_recorded_user_events(self):
        t = self.work()
        first = self.decision(t, title='합성 거절')
        self.c.decide(first, '공개하지 않음')
        odd = self.decision(t, options=['멈춤', '진행'], effects=['grant', 'deny'], title='합성 진행')
        self.c.decide(odd, '진행')
        old = self.decision(t, title='합성 옛 카드')
        self.as_before(old)
        self.c.decide(old, '지금 공개')
        q = self.question(t, '합성 버튼')
        self.c.answer(q, effect='grant')
        passed = self.c.contact('elm', 'question', '합성 전달', '질문', t)['contact']
        self.s.record_answer('elm', passed, '허용')
        # A legacy answer predating permission-card enforcement.
        self.s._run(lambda db, now: self.s._log(db, now, 'elm', passed, '카드', kind='permission'))
        self.held(t)
        view = self.c.task(t)
        review = self.c.about(t)['review_terms']
        before = self.rows()
        items = {x['id']: x for x in lookup(self.s, self.h)['items']}
        self.c.show(self.h)
        self.assertEqual([items[x]['effect'] for x in (first, odd, old, q, passed)], ['deny', 'deny', None, 'grant', None])
        self.assertEqual(self.c.task(t)['unresolved'], view['unresolved'])
        self.assertEqual(self.c.about(t)['review_terms'], review)
        self.held(t)
        self.assertEqual(self.rows(), before)

    def test_partial_search_does_not_keep_old_snapshot(self):
        for i in range(12):
            self.c.say(self.h, f'합성 표적 {i}', cards=[])
        first = lookup(self.s, self.h, query='합성')
        self.assertIn('cursor', first)
        self.c.say(self.h, '새로 쓴 합성 표적', cards=[])
        again = lookup(self.s, self.h, query='합성')
        self.assertEqual(again['messages'][0]['text'], '새로 쓴 합성 표적')

    def test_continuing_a_finished_report_does_not_change_the_end(self):
        t = self.work()
        self.c.done('elm', t, 1, 'completed', '합성 결과', ['합성 근거'])
        self.c.act(t, 2, 'accept')
        ident = int(t[2:])
        with closing(self.s._connect()) as db:
            before = tuple(dict(x) if x else None for x in _ends(db, [ident])[ident])
        self.s._run(lambda db, now: self.s._log(db, now, 'user', t, '종료 보고로 이어 씀'))
        with closing(self.s._connect()) as db:
            self.assertEqual(tuple(dict(x) if x else None for x in _ends(db, [ident])[ident]), before)

class ReadTurn(Permissions):
    def test_cancelled_waiter_does_not_start_a_read(self):
        import asyncio, threading
        from unittest.mock import patch
        from starlette.requests import Request
        from web import Web
        web = Web(self.s, self.path.parent / 'unused', chats=self.c)
        started, release, calls = threading.Event(), threading.Event(), []
        def slow(*args, **kwargs):
            calls.append(1)
            started.set()
            release.wait(5)
            return {'items': []}
        def request():
            return Request({'type': 'http', 'method': 'GET', 'path': '/api/look_back/H-1', 'path_params': {'what': 'look_back/H-1'}, 'query_string': b'', 'headers': []})
        async def run():
            with patch.object(web, '_logged_in', return_value=True), patch('web.look_back.lookup', side_effect=slow):
                first = asyncio.create_task(web.api(request()))
                try:
                    self.assertTrue(await asyncio.to_thread(started.wait, 3))
                    second = asyncio.create_task(web.api(request()))
                    for _ in range(100):
                        if web.turns.line: break
                        await asyncio.sleep(.01)
                    self.assertEqual(len(web.turns.line), 1)
                    second.cancel()
                    await asyncio.gather(second, return_exceptions=True)
                    for _ in range(100):
                        if not web.turns.line: break
                        await asyncio.sleep(.01)
                    self.assertEqual(web.turns.line, {})
                    self.assertEqual(len(calls), 1)
                finally:
                    release.set()
                    await first
                self.assertEqual(web.turns.running, 0)
        asyncio.run(run())

    def test_cancelled_request_holds_turn_until_thread_finishes(self):
        import asyncio, threading
        from unittest.mock import patch
        from starlette.requests import Request
        from web import Web
        web = Web(self.s, self.path.parent / 'unused', chats=self.c)
        started, release = threading.Event(), threading.Event()
        def slow(*args, **kwargs):
            started.set()
            release.wait(5)
            return {'items': []}
        def request():
            return Request({'type': 'http', 'method': 'GET', 'path': '/api/look_back/H-1', 'path_params': {'what': 'look_back/H-1'}, 'query_string': b'', 'headers': []})
        async def run():
            with patch.object(web, '_logged_in', return_value=True), patch('web.look_back.lookup', side_effect=slow):
                first = asyncio.create_task(web.api(request()))
                try:
                    self.assertTrue(await asyncio.to_thread(started.wait, 3))
                    first.cancel()
                    await asyncio.gather(first, return_exceptions=True)
                    self.assertEqual(web.turns.running, 1)
                finally:
                    release.set()
                    for _ in range(100):
                        if not web.turns.running: break
                        await asyncio.sleep(.01)
                self.assertEqual(web.turns.running, 0)
        asyncio.run(run())

class Lineage(Branching):
    def test_parent_tracks_moved_and_archived_lineage_without_purpose(self):
        first = self.from_words('H-1', '합성 상위')
        second = self.from_words('H-1', '합성 옮길 곳')
        child = self.below(first, '합성 하위')
        self.go(child, second)
        self.put_away(second)
        above = self.read(child)['above'][0]
        parent = lookup(self.s, child, 'elm')['parent']
        self.assertEqual(parent['chat'], above['chat'])
        self.assertTrue(parent['archived'])
        self.assertNotIn('purpose', parent)
        self.assertNotIn('messages', parent)

class ToolEntry(__import__('unittest').TestCase):
    def test_look_back_runs_through_real_mcp_line(self):
        from test_tool_line import Served
        served = Served(self)
        client = served.browser(self)
        state = client.get('/api/state').json()
        chat = next(c['id'] for c in state['chats'] if c['who'] == 'elm' and c['base'])
        async def read(session):
            return await session.call_tool('look_back', {'chat': chat})
        result = served.session(read)
        self.assertFalse(result.isError)
        self.assertEqual(json.loads(result.content[0].text)['chat'], chat)
