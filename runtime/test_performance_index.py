from contextlib import closing
import random
import threading
from unittest.mock import patch

from chat import Chats
from test_store import Case


class TakenIndex(Case):
    def test_state_omits_only_review_terms_and_detail_keeps_them(self):
        c = Chats(self.s)
        c.state()
        task = c.give('elm', '합성 요청', '합성 작업')['task']
        chat = c.task(task)['chat']
        original = c._task_view
        with patch.object(c, '_task_view', side_effect=lambda db, t, now, **kw: original(db, t, now, review_terms=True)):
            full = c.state()
        def strip_state(value):
            if isinstance(value, dict):
                return {k: strip_state(v) for k, v in value.items() if k != 'review_terms'}
            if isinstance(value, list):
                return [strip_state(v) for v in value]
            return value
        with patch.object(c, '_review_terms_view', wraps=c._review_terms_view) as view:
            compact = c.state()
            view.assert_not_called()
        self.assertNotEqual(full, compact)
        self.assertEqual(strip_state(full), compact)
        self.assertIn('review_terms', c.task(task))
        self.assertIn('review_terms', c.show(chat)['tasks'][task])

    def test_existing_database_migration_rollback_and_origin_order(self):
        c = Chats(self.s)
        home = next(x['id'] for x in c.state()['chats'] if x['who'] == 'elm')
        task = c.give('elm', '합성 요청', '합성 작업')['task']
        tid = int(task[2:])
        with closing(self.s._connect()) as db:
            db.execute('DROP INDEX messages_taken')
            # Equal timestamps and random insertion order exercise the id tie-break.
            for i in random.Random(42).sample(range(20), 20):
                db.execute("INSERT INTO messages(chat,sender,text,at,task,how) VALUES(?,?,?,?,?,'taken')",
                           (int(home[2:]), 'user', str(i), self.now, tid))
            before = [r['id'] for r in c._asked(db, tid)]
        state_before, detail_before = c.state(), c.task(task)
        Chats(self.s)  # an existing database gains the index on startup
        with closing(self.s._connect()) as db:
            plan = ' '.join(r[3] for r in db.execute("EXPLAIN QUERY PLAN SELECT MIN(id) FROM messages WHERE task=? AND how='taken'", (tid,)))
            self.assertIn('messages_taken', plan)
            self.assertEqual(before, [r['id'] for r in c._asked(db, tid)])
            db.execute('BEGIN')
            db.execute('DROP INDEX messages_taken')
            db.execute('ROLLBACK')
            self.assertIsNotNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='messages_taken'").fetchone())
        self.assertEqual(state_before, c.state())
        self.assertEqual(detail_before, c.task(task))

    def test_read_only_snapshot_can_overtake_an_existing_writer(self):
        c = Chats(self.s)
        chat = next(x for x in c.state()['chats'] if x['who'] == 'elm')
        result, started, finished = [], threading.Event(), threading.Event()
        def get_state():
            started.set()
            result.append(c.state())
            finished.set()
        with closing(self.s._connect()) as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('UPDATE chats SET title=? WHERE id=?', ('합성 변경', int(chat['id'][2:])))
            worker = threading.Thread(target=get_state)
            worker.start()
            self.assertTrue(started.wait(2))
            self.assertFalse(finished.wait(.1))
            stale = self.s._look(lambda rd, now: rd.execute('SELECT title FROM chats WHERE id=?', (int(chat['id'][2:]),)).fetchone()[0])
            self.assertEqual(stale, chat['title'])
            db.execute('COMMIT')
            worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(next(x['title'] for x in result[0]['chats'] if x['id'] == chat['id']), '합성 변경')
